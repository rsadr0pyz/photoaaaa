#include <stdio.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <linux/videodev2.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "driver/uart.h"
#include "esp_log.h"

#include "esp_video_init.h"
#include "esp_video_device.h"

#define TAG "CAPTURA_P4"

#define CAM_SCCB_I2C_PORT 0
#define CAM_SCCB_SCL_PIN  8
#define CAM_SCCB_SDA_PIN  7
#define CAM_BUFFER_COUNT  2

#define DATA_UART_NUM     UART_NUM_0
#define DATA_BAUD_RATE    2000000  // Se ficar estável, pode testar 3000000

typedef struct __attribute__((packed)) {
    char magic[4];      // "IMG0"
    uint32_t width;
    uint32_t height;
    uint32_t size;
} frame_header_t;

typedef struct {
    void *start;
    size_t length;
} cam_buf_t;

static int cam_fd = -1;
static cam_buf_t cam_bufs[CAM_BUFFER_COUNT];
static uint32_t frame_width = 0;
static uint32_t frame_height = 0;

static bool write_all_uart(const uint8_t *data, size_t len) {
    size_t sent = 0;
    while (sent < len) {
        size_t chunk = (len - sent > 4096) ? 4096 : (len - sent);
        int written = uart_write_bytes(DATA_UART_NUM, (const char *)(data + sent), chunk);
        if (written < 0) {
            return false;
        }
        sent += (size_t)written;
    }
    return (uart_wait_tx_done(DATA_UART_NUM, pdMS_TO_TICKS(10000)) == ESP_OK);
}

static esp_err_t init_camera(void) {
    const esp_video_init_csi_config_t csi_config = {
        .sccb_config = {
            .init_sccb = true,
            .i2c_config = {
                .port = CAM_SCCB_I2C_PORT,
                .scl_pin = CAM_SCCB_SCL_PIN,
                .sda_pin = CAM_SCCB_SDA_PIN,
            },
            .freq = 100000,
        },
        .reset_pin = -1,
        .pwdn_pin = -1,
    };

    const esp_video_init_config_t video_config = {
        .csi = &csi_config,
    };

    esp_err_t err = esp_video_init(&video_config);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "esp_video_init falhou: %s", esp_err_to_name(err));
        return err;
    }

    cam_fd = open(ESP_VIDEO_MIPI_CSI_DEVICE_NAME, O_RDWR);
    if (cam_fd < 0) {
        ESP_LOGE(TAG, "Falha ao abrir %s", ESP_VIDEO_MIPI_CSI_DEVICE_NAME);
        return ESP_FAIL;
    }

    struct v4l2_format fmt = { .type = V4L2_BUF_TYPE_VIDEO_CAPTURE };
    if (ioctl(cam_fd, VIDIOC_G_FMT, &fmt) < 0) {
        ESP_LOGE(TAG, "VIDIOC_G_FMT falhou");
        return ESP_FAIL;
    }

    fmt.fmt.pix.pixelformat = V4L2_PIX_FMT_RGB565;
    if (ioctl(cam_fd, VIDIOC_S_FMT, &fmt) < 0) {
        ESP_LOGE(TAG, "VIDIOC_S_FMT (RGB565) falhou");
        return ESP_FAIL;
    }

    frame_width = fmt.fmt.pix.width;
    frame_height = fmt.fmt.pix.height;
    ESP_LOGI(TAG, "Câmera configurada: %lux%lu RGB565",
             (unsigned long)frame_width, (unsigned long)frame_height);

    struct v4l2_requestbuffers req = {
        .count = CAM_BUFFER_COUNT,
        .type = V4L2_BUF_TYPE_VIDEO_CAPTURE,
        .memory = V4L2_MEMORY_MMAP,
    };
    if (ioctl(cam_fd, VIDIOC_REQBUFS, &req) < 0) {
        ESP_LOGE(TAG, "VIDIOC_REQBUFS falhou");
        return ESP_FAIL;
    }

    for (int i = 0; i < CAM_BUFFER_COUNT; i++) {
        struct v4l2_buffer buf = {
            .type = V4L2_BUF_TYPE_VIDEO_CAPTURE,
            .memory = V4L2_MEMORY_MMAP,
            .index = i,
        };
        if (ioctl(cam_fd, VIDIOC_QUERYBUF, &buf) < 0) {
            ESP_LOGE(TAG, "VIDIOC_QUERYBUF falhou");
            return ESP_FAIL;
        }
        cam_bufs[i].length = buf.length;
        cam_bufs[i].start = mmap(NULL, buf.length, PROT_READ | PROT_WRITE,
                                 MAP_SHARED, cam_fd, buf.m.offset);
        if (cam_bufs[i].start == MAP_FAILED) {
            ESP_LOGE(TAG, "mmap falhou");
            return ESP_FAIL;
        }
        if (ioctl(cam_fd, VIDIOC_QBUF, &buf) < 0) {
            ESP_LOGE(TAG, "VIDIOC_QBUF falhou");
            return ESP_FAIL;
        }
    }

    int type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    if (ioctl(cam_fd, VIDIOC_STREAMON, &type) < 0) {
        ESP_LOGE(TAG, "VIDIOC_STREAMON falhou");
        return ESP_FAIL;
    }

    return ESP_OK;
}

static void init_highspeed_uart(void) {
    // Desliga todos os logs para não sujar o stream binário na UART0
    esp_log_level_set("*", ESP_LOG_NONE);

    const uart_config_t uart_cfg = {
        .baud_rate = DATA_BAUD_RATE,
        .data_bits = UART_DATA_8_BITS,
        .parity    = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };

    ESP_ERROR_CHECK(uart_driver_install(DATA_UART_NUM, 1024, 8192, 0, NULL, 0));
    ESP_ERROR_CHECK(uart_param_config(DATA_UART_NUM, &uart_cfg));
    ESP_ERROR_CHECK(uart_set_pin(DATA_UART_NUM, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE,
                                 UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE));
}

static void send_single_frame(void) {
    struct v4l2_buffer buf;

    // 1. Descarta frames antigos enfileirados antes do comando
    for (int i = 0; i < CAM_BUFFER_COUNT; i++) {
        memset(&buf, 0, sizeof(buf));
        buf.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
        buf.memory = V4L2_MEMORY_MMAP;
        if (ioctl(cam_fd, VIDIOC_DQBUF, &buf) == 0) {
            ioctl(cam_fd, VIDIOC_QBUF, &buf);
        }
    }

    // 2. Captura o frame atual
    memset(&buf, 0, sizeof(buf));
    buf.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    buf.memory = V4L2_MEMORY_MMAP;
    if (ioctl(cam_fd, VIDIOC_DQBUF, &buf) < 0) {
        return;
    }

    frame_header_t hdr = {
        .magic  = { 'I', 'M', 'G', '0' },
        .width  = frame_width,
        .height = frame_height,
        .size   = buf.bytesused,
    };

    write_all_uart((const uint8_t *)&hdr, sizeof(hdr));
    write_all_uart((const uint8_t *)cam_bufs[buf.index].start, hdr.size);

    ioctl(cam_fd, VIDIOC_QBUF, &buf);
}

void app_main(void) {
    if (init_camera() != ESP_OK) {
        ESP_LOGE(TAG, "Falha na inicialização da câmera");
        return;
    }

    ESP_LOGI(TAG, "Pronta! Trocando UART0 para %d bps (modo binario)...", DATA_BAUD_RATE);
    fflush(stdout);
    vTaskDelay(pdMS_TO_TICKS(100));

    init_highspeed_uart();

    uint8_t cmd = 0;
    while (1) {
        int len = uart_read_bytes(DATA_UART_NUM, &cmd, 1, pdMS_TO_TICKS(100));
        if (len == 1 && cmd == 'C') {
            send_single_frame();
        }
    }
}
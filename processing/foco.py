import struct
import time
import cv2
import numpy as np
import serial

PORT = "/dev/ttyACM0"
BAUDRATE = 2_000_000
TIMEOUT_S = 15.0

def open_serial_no_reset(port: str, baudrate: int, timeout: float) -> serial.Serial:
    ser = serial.Serial()
    ser.port = port
    ser.baudrate = baudrate
    ser.timeout = timeout
    ser.dtr = False
    ser.rts = False
    ser.open()
    return ser

def read_exact(ser: serial.Serial, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = ser.read(n - len(buf))
        if not chunk:
            raise TimeoutError(f"Timeout lendo dados ({len(buf)}/{n} bytes)")
        buf.extend(chunk)
    return bytes(buf)

def request_frame(ser: serial.Serial) -> np.ndarray:
    ser.timeout = 0.2
    window = bytearray()

    for _ in range(5):
        ser.reset_input_buffer()
        ser.write(b"C")
        ser.flush()

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            b = ser.read(1)
            if not b:
                continue
            window.extend(b)
            if len(window) > 4:
                del window[0]
            if bytes(window) == b"IMG0":
                ser.timeout = TIMEOUT_S
                width, height, size = struct.unpack("<III", read_exact(ser, 12))
                raw = read_exact(ser, size)

                # Se as cores estiverem invertidas, troque "<u2" por ">u2"
                pixels = np.frombuffer(raw, dtype="<u2").reshape((height, width))
                r = ((pixels >> 11) & 0x1F) * 255 // 31
                g = ((pixels >> 5) & 0x3F) * 255 // 63
                b_ch = (pixels & 0x1F) * 255 // 31
                # OpenCV usa BGR
                return np.dstack((b_ch, g, r)).astype(np.uint8)

    raise TimeoutError("Sem resposta IMG0 da ESP32-P4")

def main():
    max_score = 0.0
    with open_serial_no_reset(PORT, BAUDRATE, TIMEOUT_S) as ser:
        time.sleep(2.0)
        print("Ajuste o foco girando a lente. Pressione 'q' na janela para sair ou 'r' para zerar o pico.")

        while True:
            frame = request_frame(ser)
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            score = cv2.Laplacian(gray, cv2.CV_64F).var()
            if score > max_score:
                max_score = score

            display = frame.copy()
            cv2.putText(display, f"Nitidez: {score:.1f}  (Pico: {max_score:.1f})",
                        (15, 35), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 2)
            cv2.imshow("Foco OV5647 (q = sair, r = zerar pico)", display)

            key = cv2.waitKey(1) & 0xFF
            if key == ord("q"):
                break
            elif key == ord("r"):
                max_score = 0.0

    cv2.destroyAllWindows()

if __name__ == "__main__":
    main()
import struct
import time
import numpy as np
import serial
from PIL import Image

PORT = "/dev/ttyACM0"
BAUDRATE = 2_000_000   # Deve bater com DATA_BAUD_RATE no firmware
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
            raise TimeoutError(f"Timeout lendo dados ({len(buf)}/{n} bytes recebidos)")
        buf.extend(chunk)
    return bytes(buf)

def wait_for_magic(ser: serial.Serial, magic: bytes = b"IMG0") -> None:
    window = bytearray()
    deadline = time.monotonic() + ser.timeout
    while time.monotonic() < deadline:
        b = ser.read(1)
        if not b:
            continue
        window.extend(b)
        if len(window) > len(magic):
            del window[0]
        if bytes(window) == magic:
            return
    raise TimeoutError("Timeout aguardando cabeçalho IMG0")

def rgb565_to_rgb888(raw: bytes, width: int, height: int, endian: str = "<u2") -> np.ndarray:
    # Se as cores ficarem invertidas/esverdeadas, troque endian para ">u2"
    pixels = np.frombuffer(raw, dtype=endian).reshape((height, width))
    r = ((pixels >> 11) & 0x1F) * 255 // 31
    g = ((pixels >> 5) & 0x3F) * 255 // 63
    b = (pixels & 0x1F) * 255 // 31
    return np.dstack((r, g, b)).astype(np.uint8)

def request_and_wait_magic(ser: serial.Serial, magic: bytes = b"IMG0", retries: int = 5) -> None:
    ser.timeout = 0.2
    window = bytearray()
    total_rx = 0

    for attempt in range(1, retries + 1):
        ser.reset_input_buffer()
        ser.write(b"C")
        ser.flush()
        print(f"Enviado 'C' (tentativa {attempt}/{retries})...")

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            b = ser.read(1)
            if not b:
                continue
            total_rx += 1
            window.extend(b)
            if len(window) > len(magic):
                del window[0]
            if bytes(window) == magic:
                ser.timeout = TIMEOUT_S
                return

    raise TimeoutError(f"Timeout aguardando IMG0 (bytes recebidos no total: {total_rx})")

def main():
    with open_serial_no_reset(PORT, BAUDRATE, TIMEOUT_S) as ser:
        ser.reset_input_buffer()

        t0 = time.perf_counter()
        ser.write(b"C")
        ser.flush()

        request_and_wait_magic(ser, b"IMG0")
        width, height, size = struct.unpack("<III", read_exact(ser, 12))

        raw = read_exact(ser, size)
        dt = time.perf_counter() - t0

        kb_s = (size / 1024) / dt
        print(f"Recebido: {width}x{height} ({size} bytes) em {dt*1000:.1f} ms ({kb_s:.1f} KB/s)")

        with open("captura.rgb565", "wb") as f:
            f.write(raw)

        img = Image.fromarray(rgb565_to_rgb888(raw, width, height), mode="RGB")
        img.save("captura.png")
        print("Salvo em captura.png e captura.rgb565")

if __name__ == "__main__":
    main()
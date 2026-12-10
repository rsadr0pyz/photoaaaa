import os
import struct
import time
from pathlib import Path

import cv2
import numpy as np
import pandas as pd
import serial
from PIL import Image

# ==============================================================================
# 1. CONFIGURAÇÕES
# ==============================================================================
PORT = "/dev/ttyACM0"
BAUDRATE = 2_000_000
TIMEOUT_S = 15.0
RGB565_ENDIAN = "<u2"       # Troque para ">u2" se as cores ficarem invertidas

SCREEN_WIDTH = 1920         # Resolução do monitor onde as fotos serão exibidas
SCREEN_HEIGHT = 1080
DISPLAY_DELAY_S = 0.3      # Tempo após trocar a imagem na tela antes de disparar 'C'

SKIP_EXISTING = True        # True = pula imagens já salvas (permite pausar e retomar)
SAVE_RAW_RGB565 = False     # True = além do .png, salva também o arquivo .rgb565 cru

# Caminhos (ajuste para a sua máquina)
PAD_IN_DIR = Path("/home/hpsousa/Área de Trabalho/old_database/pad25/anonymous-images")
PAD_OUT_DIR = Path("/home/hpsousa/Área de Trabalho/new_database/pad25")
PAD_CSV_PATH = Path("/home/hpsousa/Área de Trabalho/old_database/pad25/anonymous-metadata-full.csv")

REDDIT_IN_DIR = Path("/home/hpsousa/Área de Trabalho/old_database/reddit/reddit")
REDDIT_OUT_DIR = Path("/home/hpsousa/Área de Trabalho/new_database/reddit")

VALID_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}


# ==============================================================================
# 2. COMUNICAÇÃO SERIAL COM A ESP32-P4
# ==============================================================================
def open_serial_no_reset(port: str, baudrate: int, timeout: float) -> serial.Serial:
    ser = serial.Serial()
    ser.port = port
    ser.baudrate = baudrate
    ser.timeout = timeout
    ser.dtr = False
    ser.rts = False
    ser.open()
    time.sleep(2.0)  # Aguarda fim do boot caso o Linux tenha pulsado DTR ao abrir
    return ser


def read_exact(ser: serial.Serial, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = ser.read(n - len(buf))
        if not chunk:
            raise TimeoutError(f"Timeout lendo dados ({len(buf)}/{n} bytes)")
        buf.extend(chunk)
    return bytes(buf)


def rgb565_to_rgb888(raw: bytes, width: int, height: int, endian: str = RGB565_ENDIAN) -> np.ndarray:
    pixels = np.frombuffer(raw, dtype=endian).reshape((height, width))
    r = ((pixels >> 11) & 0x1F) * 255 // 31
    g = ((pixels >> 5) & 0x3F) * 255 // 63
    b = (pixels & 0x1F) * 255 // 31
    return np.dstack((r, g, b)).astype(np.uint8)


def request_frame(ser: serial.Serial, retries: int = 5) -> tuple[np.ndarray, bytes, int, int]:
    """Solicita 1 frame para a ESP32-P4 e retorna (rgb888_array, raw_bytes, width, height)."""
    window = bytearray()

    for attempt in range(1, retries + 1):
        ser.timeout = 0.2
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
                rgb = rgb565_to_rgb888(raw, width, height)
                return rgb, raw, width, height

        print(f"  [Aviso] Sem resposta na tentativa {attempt}/{retries}, tentando novamente...")

    raise TimeoutError("ESP32-P4 não respondeu ao comando 'C' com cabeçalho IMG0.")


# ==============================================================================
# 3. EXIBIÇÃO EM TELA CHEIA (SEM DISTORÇÃO)
# ==============================================================================
def fit_to_screen(img_bgr: np.ndarray, screen_w: int, screen_h: int) -> np.ndarray:
    """Centraliza a imagem em um fundo preto mantendo a proporção original."""
    h, w = img_bgr.shape[:2]
    scale = min(screen_w / w, screen_h / h)
    new_w, new_h = int(w * scale), int(h * scale)

    interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC
    resized = cv2.resize(img_bgr, (new_w, new_h), interpolation=interp)

    canvas = np.zeros((screen_h, screen_w, 3), dtype=np.uint8)
    y0 = (screen_h - new_h) // 2
    x0 = (screen_w - new_w) // 2
    canvas[y0:y0 + new_h, x0:x0 + new_w] = resized
    return canvas


def setup_fullscreen_window(win_name: str = "DatasetDisplay") -> str:
    cv2.namedWindow(win_name, cv2.WINDOW_NORMAL)
    cv2.setWindowProperty(win_name, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)
    return win_name


# ==============================================================================
# 4. MONTAGEM DOS DATASETS (PAD, REDDIT OU AMBOS)
# ==============================================================================
def build_dataset(mode: str = "reddit") -> pd.DataFrame:
    """
    mode:
      - "reddit": lista arquivos da pasta do Reddit
      - "pad": lê img-id do CSV do PAD
      - "ambos": concatena Reddit + PAD
    """
    dfs = []

    if mode in ("reddit", "ambos"):
        reddit_files = sorted(
            f for f in os.listdir(REDDIT_IN_DIR)
            if Path(f).suffix.lower() in VALID_EXTS
        )
        reddit_df = pd.DataFrame({
            "img-id": reddit_files,
            "in_fold": REDDIT_IN_DIR,
            "out_fold": REDDIT_OUT_DIR,
        })
        dfs.append(reddit_df)

    if mode in ("pad", "ambos"):
        pad_df = pd.read_csv(PAD_CSV_PATH)[["img-id"]].copy()
        # Garante extensão .png apenas se o img-id ainda não tiver extensão
        pad_df["img-id"] = pad_df["img-id"].astype(str).apply(
            lambda name: name if Path(name).suffix else f"{name}.png"
        )
        pad_df["in_fold"] = PAD_IN_DIR
        pad_df["out_fold"] = PAD_OUT_DIR
        dfs.append(pad_df)

    if not dfs:
        raise ValueError(f"Modo inválido: {mode!r}. Use 'reddit', 'pad' ou 'ambos'.")

    return pd.concat(dfs, ignore_index=True)


# ==============================================================================
# 5. FUNÇÃO DE TESTE RÁPIDO (1 FOTO -> teste.png)
# ==============================================================================
def capturar_teste(
    output_path: str | Path = "teste.png",
    imagem_na_tela: str | Path | None = None,
) -> None:
    """
    Tira uma única foto com a ESP32-P4 e salva em `teste.png`.
    - Se `imagem_na_tela` for None: fotografa o que já estiver na frente da câmera.
    - Se `imagem_na_tela` for um caminho de imagem: exibe em tela cheia antes de fotografar.
    """
    win_name = None
    try:
        if imagem_na_tela is not None:
            img_bgr = cv2.imread(str(imagem_na_tela))
            if img_bgr is None:
                raise FileNotFoundError(f"Não foi possível abrir a imagem de teste: {imagem_na_tela}")
            win_name = setup_fullscreen_window()
            cv2.imshow(win_name, fit_to_screen(img_bgr, SCREEN_WIDTH, SCREEN_HEIGHT))
            cv2.waitKey(1)
            time.sleep(DISPLAY_DELAY_S)

        with open_serial_no_reset(PORT, BAUDRATE, TIMEOUT_S) as ser:
            t0 = time.perf_counter()
            rgb, raw, width, height = request_frame(ser)
            dt = time.perf_counter() - t0

        out = Path(output_path)
        Image.fromarray(rgb, mode="RGB").save(out)
        if SAVE_RAW_RGB565:
            out.with_suffix(".rgb565").write_bytes(raw)

        print(f"[TESTE] Salvo em {out.resolve()} ({width}x{height}) em {dt*1000:.1f} ms")
    finally:
        if win_name is not None:
            cv2.destroyAllWindows()


# ==============================================================================
# 6. LOOP AUTOMATIZADO DO DATASET
# ==============================================================================
def executar_coleta(dataset: pd.DataFrame) -> None:
    total = len(dataset)
    if total == 0:
        print("Dataset vazio. Nada para capturar.")
        return

    # Garante que todas as pastas de saída existam
    for out_dir in dataset["out_fold"].unique():
        Path(out_dir).mkdir(parents=True, exist_ok=True)

    win_name = setup_fullscreen_window()
    capturadas = 0
    puladas = 0
    erros = 0
    t_inicio = time.perf_counter()

    try:
        with open_serial_no_reset(PORT, BAUDRATE, TIMEOUT_S) as ser:
            for idx, row in dataset.iterrows():
                img_name = row["img-id"]
                in_path = Path(row["in_fold"]) / img_name
                # Salva sempre como .png (sem compressão com perda) mantendo o nome base
                out_path = Path(row["out_fold"]) / (Path(img_name).stem + ".png")

                if SKIP_EXISTING and out_path.exists():
                    puladas += 1
                    continue

                img_bgr = cv2.imread(str(in_path))
                if img_bgr is None:
                    print(f"[{idx + 1}/{total}] ERRO ao ler {in_path} — pulando.")
                    erros += 1
                    continue

                # 1. Exibe a imagem em tela cheia
                canvas = fit_to_screen(img_bgr, SCREEN_WIDTH, SCREEN_HEIGHT)
                cv2.imshow(win_name, canvas)

                # Permite cancelar com 'q' ou ESC
                key = cv2.waitKey(1) & 0xFF
                if key in (ord("q"), 27):
                    print("\nColeta interrompida pelo usuário.")
                    break

                # 2. Aguarda atualização do monitor e exposição da câmera
                time.sleep(DISPLAY_DELAY_S)

                # 3. Pede o frame para a ESP32-P4 e salva
                try:
                    t0 = time.perf_counter()
                    rgb, raw, width, height = request_frame(ser)
                    Image.fromarray(rgb, mode="RGB").save(out_path)
                    if SAVE_RAW_RGB565:
                        out_path.with_suffix(".rgb565").write_bytes(raw)

                    capturadas += 1
                    dt_frame = (time.perf_counter() - t0) * 1000
                    print(f"[{idx + 1}/{total}] OK: {out_path.name} ({width}x{height}, {dt_frame:.0f} ms)")
                except Exception as e:
                    print(f"[{idx + 1}/{total}] FALHA na captura de {img_name}: {e}")
                    erros += 1
    finally:
        cv2.destroyAllWindows()
        elapsed = time.perf_counter() - t_inicio
        print(
            f"\nResumo: {capturadas} capturadas | {puladas} puladas | "
            f"{erros} erros | tempo total: {elapsed:.1f} s"
        )


# ==============================================================================
# 7. PONTO DE ENTRADA (ESCOLHA TESTE OU COLETA COMPLETA)
# ==============================================================================
if __name__ == "__main__":
    # --- OPÇÃO A: Teste rápido de 1 foto (para foco, cores, enquadramento) ---
    capturar_teste("teste.png")
    # Ou exibindo uma imagem específica em tela cheia antes de bater a foto:
    # capturar_teste("teste.png", imagem_na_tela="/home/hpsousa/Downloads/teste.jpeg")

    # --- OPÇÃO B: Coleta automatizada do dataset ---
    # Troque o modo para "reddit", "pad" ou "ambos" e comente a linha acima:
    #df = build_dataset(mode="pad")
    #executar_coleta(df)
"""
╔══════════════════════════════════════════════════════════════════════════════╗
║                     THRUDHEIM — CLONADOR DE ALTA VELOCIDADE                  ║
║   Login Integrado • Seletor Visual de Canais & Tópicos • Fila Sequencial     ║
║      Batch Forwarding Máxima Velocidade • Escudo Anti-Ban Adaptativo         ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

import os
import threading
import webbrowser

import uvicorn

from app.server import app


def main() -> None:
    host = os.getenv("THRUDHEIM_HOST", "127.0.0.1")
    port = int(os.getenv("THRUDHEIM_PORT", "8765"))
    url = f"http://{host}:{port}"

    print("=" * 64)
    print(f"  THRUDHEIM rodando em: {url}")
    print("  Pressione CTRL+C para encerrar.")
    print("=" * 64)

    if os.getenv("THRUDHEIM_NO_BROWSER", "").lower() not in ("1", "true", "yes"):
        threading.Timer(1.3, lambda: webbrowser.open(url)).start()

    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()

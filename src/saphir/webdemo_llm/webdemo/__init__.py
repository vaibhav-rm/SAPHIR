"""Browser demo for SAPHIR: real ggwave over air, laptop <-> phone.

The static assets in this directory are shipped as package data. Run the demo
with ``saphir-web`` (HTTPS + QR codes for a phone) or ``python -m
saphir.webdemo``.
"""

from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent

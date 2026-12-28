#!/usr/bin/env python3
"""Cria os MP3 das 256 expressões tonais contidas no HTML, usando edge-tts."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PATTERN = re.compile(r"[1-4]{4}\Z")
DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"


def find_html():
    for name in ("index(5).html", "index.html", "jogo_tons_mandarim.html"):
        path = ROOT / name
        if path.is_file():
            return path
    return ROOT / "index.html"


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--html", type=Path, default=find_html(),
                        help="HTML do jogo; padrão: index(5).html ou index.html ao lado do script")
    parser.add_argument("--output", type=Path, help="Padrão: pasta audio/ ao lado do HTML")
    parser.add_argument("--voice", default=DEFAULT_VOICE, help="Voz do edge-tts")
    parser.add_argument("--rate", default="+0%", help="Velocidade de geração (ex.: --rate=-15%%)")
    parser.add_argument("--tons", nargs="+", help="Gera apenas as combinações indicadas (ex.: 1111 3333 4444)")
    parser.add_argument("--force", action="store_true", help="Regenera áudios válidos")
    parser.add_argument("--check", action="store_true", help="Verifica áudios, sem chamar edge-tts")
    parser.add_argument("--dry-run", action="store_true", help="Lista os áudios a gerar, sem chamar edge-tts")
    parser.add_argument("--retries", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=90)
    parser.add_argument("--delay", type=float, default=0.4, help="Pausa entre chamadas, em segundos")
    a = parser.parse_args()
    if a.check and a.dry_run:
        parser.error("Escolha --check ou --dry-run.")
    if a.retries < 1 or a.timeout <= 0 or a.delay < 0:
        parser.error("Retries e timeout devem ser positivos; delay deve ser >= 0.")
    if a.tons and any(not PATTERN.fullmatch(t) for t in a.tons):
        parser.error("Cada combinação deve conter quatro dígitos entre 1 e 4.")
    a.html = a.html.resolve()
    a.output = a.output.resolve() if a.output else a.html.parent / "audio"
    return a


def load_data(path):
    source = path.read_text(encoding="utf-8-sig")
    # Parse only JSON; do not execute JavaScript embedded in the HTML.
    match = re.search(r"\bconst\s+DATA\s*=\s*", source)
    if not match:
        raise ValueError("A lista DATA não foi encontrada no HTML.")
    rows, _ = json.JSONDecoder().raw_decode(source[match.end():])
    if not isinstance(rows, list):
        raise ValueError("DATA não é uma lista.")
    seen = set()
    for row in rows:
        tone = row.get("tons", "")
        if not isinstance(tone, str) or not PATTERN.fullmatch(tone) or tone in seen:
            raise ValueError(f"Combinação inválida ou repetida: {tone!r}")
        if not isinstance(row.get("hanzi"), str) or not row["hanzi"].strip():
            raise ValueError(f"Hanzi ausente na combinação {tone}")
        seen.add(tone)
    if len(rows) != 256:
        raise ValueError(f"Esperadas 256 combinações; encontradas {len(rows)}.")
    return sorted(rows, key=lambda row: row["tons"])


def valid_mp3(path):
    try:
        if path.stat().st_size < 128:
            return False
        with path.open("rb") as f:
            header = f.read(3)
        return header.startswith(b"ID3") or (len(header) >= 2 and header[0] == 255 and header[1] & 224 == 224)
    except OSError:
        return False


def signature(row, a):
    raw = json.dumps([row["hanzi"], a.voice, a.rate], ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def load_manifest(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (ValueError, OSError):
        return {}


def write_manifest(path, records):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix=".manifest-",
                                     suffix=".json", dir=path.parent, delete=False) as f:
        temporary = Path(f.name)
        json.dump(records, f, ensure_ascii=False, indent=2, sort_keys=True)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def generate(row, a, exe):
    target = a.output / (row["tons"] + ".mp3")
    for attempt in range(1, a.retries + 1):
        with tempfile.NamedTemporaryFile(prefix="." + row["tons"] + "-", suffix=".mp3",
                                         dir=a.output, delete=False) as f:
            temporary = Path(f.name)
        try:
            subprocess.run([exe, "--voice", a.voice, "--rate=" + a.rate,
                            "--text", row["hanzi"], "--write-media", str(temporary)],
                           check=True, timeout=a.timeout, stdout=subprocess.DEVNULL)
            if not valid_mp3(temporary):
                raise RuntimeError("MP3 vazio ou inválido.")
            temporary.replace(target)
            return True
        except (OSError, RuntimeError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            print(f"  tentativa {attempt}/{a.retries}: {e}", file=sys.stderr)
            if attempt < a.retries:
                time.sleep(min(20, 2 ** attempt))
        finally:
            temporary.unlink(missing_ok=True)
    return False


def main():
    a = parse_args()
    try:
        rows = load_data(a.html)
    except (OSError, ValueError, TypeError, AttributeError) as e:
        print(f"Erro ao ler {a.html}: {e}", file=sys.stderr)
        return 2
    if a.tons:
        rows = [row for row in rows if row["tons"] in set(a.tons)]
    manifest_path = a.output / ".edge-tts-manifest.json"
    records = load_manifest(manifest_path)

    def current(row):
        tone = row["tons"]
        return (valid_mp3(a.output / (tone + ".mp3")) and
                records.get(tone) == signature(row, a))

    pending = [r for r in rows if (a.force and not a.check) or not current(r)]
    print(f"HTML: {a.html}\nDestino: {a.output}")
    print(f"Selecionados: {len(rows)} | a gerar/atualizar: {len(pending)} | válidos: {len(rows)-len(pending)}")
    if a.dry_run or a.check:
        for r in pending:
            print(f"{r['tons']}.mp3\t{r['hanzi']}\t{r.get('pinyin', '')}")
        return 1 if a.check and pending else 0
    if not pending:
        return 0

    exe = shutil.which("edge-tts")
    if not exe:
        print("Instale edge-tts: pipx install edge-tts", file=sys.stderr)
        return 2
    a.output.mkdir(parents=True, exist_ok=True)
    failed = []
    for i, row in enumerate(pending, 1):
        tone = row["tons"]
        print(f"[{i}/{len(pending)}] {tone} · {row['hanzi']} · {row.get('pinyin', '')}", flush=True)
        if generate(row, a, exe):
            records[tone] = signature(row, a)
            write_manifest(manifest_path, records)
        else:
            failed.append(tone)
        if i < len(pending):
            time.sleep(a.delay)
    print(f"Gerados: {len(pending)-len(failed)} | falhas: {len(failed)}")
    if failed:
        print("Falhas: " + ", ".join(failed), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nInterrompido. Os arquivos já concluídos foram preservados.", file=sys.stderr)
        sys.exit(130)

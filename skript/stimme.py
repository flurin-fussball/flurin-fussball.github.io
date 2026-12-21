#!/usr/bin/env python3
"""Kuenstliche Stimmen fuer Morgen-Radio und Stadionsprecher (laeuft nur auf dem M5).

Die Stimmen gehoeren zu keinem echten Menschen: Sie werden einmal mit dem Qwen3-TTS-Modell «VoiceDesign»
aus einer Beschreibung entworfen (Befehl `entwerfen`) und als kurze Vorlage gespeichert. Danach spricht das
Qwen3-TTS-Modell «Base» jeden neuen Text in genau dieser Stimme (Klon der kuenstlichen Vorlage).

Aufruf (mit der Python-Umgebung, in der qwen-tts installiert ist):
  python -I skript/stimme.py entwerfen          # Probestimmen erzeugen (Ordner STIMMEN/proben)
  python -I skript/stimme.py waehlen radio 1    # Probe 1 als Radio-Stimme festlegen
"""
import os
import re
import shutil
import sys
import time

STIMMEN = os.environ.get("FF_STIMMEN", os.path.expanduser("~/projekte/flurin-stimme"))
DESIGN = os.path.join(STIMMEN, "modell-voicedesign")
BASE = os.environ.get("FF_TTS_BASE", os.path.expanduser("~/wellenscanner/stimme/modell-base"))

ROLLEN = {
    "radio": {
        "beschreibung": ("A warm, friendly young female radio presenter. Clear, natural standard German pronunciation, "
                         "cheerful and lively but calm, moderate speaking pace, close microphone, studio quality."),
        "text": ("Guten Morgen und herzlich willkommen beim Morgen-Radio! Hier kommen die wichtigsten Resultate "
                 "von gestern, die Tabellen und die Spiele von heute. Viel Spass beim Zuhören!"),
    },
    "stadion": {
        "beschreibung": ("An enthusiastic male football stadium announcer with a powerful, deep, booming voice. "
                         "Speaks German, very excited and loud, stretches the word Tor, like a public address system in a stadium."),
        "text": "Toooor! Tor für den FC Zürich! Der Torschütze heisst Marco Müller! Neuer Spielstand: zwei zu eins!",
    },
}


def _torch():
    import torch
    torch.set_num_threads(os.cpu_count() or 8)
    return torch


def speichern(pfad, audio, sr):
    """Schreibt WAV oder MP3 (nach Dateiendung), atomar."""
    import numpy as np
    import soundfile as sf
    audio = np.asarray(audio, dtype="float32").reshape(-1)
    spitze = float(np.max(np.abs(audio))) if audio.size else 0.0
    if spitze > 0:
        audio = audio * min(1.0, 0.95 / spitze)
    tmp = pfad + ".neu"
    if pfad.endswith(".mp3"):
        sf.write(tmp, audio, sr, format="MP3")
    else:
        sf.write(tmp, audio, sr, format="WAV")
    os.replace(tmp, pfad)
    return len(audio) / sr


def entwerfen(anzahl=2):
    torch = _torch()
    from qwen_tts import Qwen3TTSModel
    ziel = os.path.join(STIMMEN, "proben")
    os.makedirs(ziel, exist_ok=True)
    t0 = time.time()
    m = Qwen3TTSModel.from_pretrained(DESIGN, device_map="cpu", dtype=torch.float32)
    for rolle, r in ROLLEN.items():
        for i in range(1, anzahl + 1):
            torch.manual_seed(1000 + i)
            wavs, sr = m.generate_voice_design(text=r["text"], language="German", instruct=r["beschreibung"])
            pfad = os.path.join(ziel, "%s-%d.wav" % (rolle, i))
            dauer = speichern(pfad, wavs[0], sr)
            speichern(pfad[:-4] + ".mp3", wavs[0], sr)
            with open(pfad[:-4] + ".txt", "w", encoding="utf8") as f:
                f.write(r["text"])
            print("%s: %.1f s Audio, nach %.0f s" % (pfad, dauer, time.time() - t0), flush=True)


def waehlen(rolle, nr):
    quelle = os.path.join(STIMMEN, "proben", "%s-%s" % (rolle, nr))
    for endung in (".wav", ".txt"):
        shutil.copyfile(quelle + endung, os.path.join(STIMMEN, rolle + endung))
    print("Stimme %s = Probe %s" % (rolle, nr))


class Sprecher:
    """Spricht Texte in den festgelegten kuenstlichen Stimmen (Modell wird nur einmal geladen)."""

    def __init__(self):
        self.torch = _torch()
        from qwen_tts import Qwen3TTSModel
        self.m = Qwen3TTSModel.from_pretrained(BASE, device_map="cpu", dtype=self.torch.float32)
        self.prompts = {}

    def prompt(self, rolle):
        if rolle not in self.prompts:
            wav = os.path.join(STIMMEN, rolle + ".wav")
            with open(os.path.join(STIMMEN, rolle + ".txt"), encoding="utf8") as f:
                text = f.read().strip()
            self.prompts[rolle] = self.m.create_voice_clone_prompt(ref_audio=wav, ref_text=text)
        return self.prompts[rolle]

    @staticmethod
    def stuecke(text, grenze=280):
        saetze = re.split(r"(?<=[.!?])\s+", text.strip())
        aus, cur = [], ""
        for s in saetze:
            if cur and len(cur) + len(s) + 1 > grenze:
                aus.append(cur)
                cur = s
            else:
                cur = (cur + " " + s).strip()
        if cur:
            aus.append(cur)
        return aus

    def sprechen(self, rolle, text, pfad, pause=0.35):
        import numpy as np
        teile, sr = [], 24000
        for s in self.stuecke(text):
            self.torch.manual_seed(42)
            wavs, sr = self.m.generate_voice_clone(text=s, language="German", voice_clone_prompt=self.prompt(rolle))
            teile += [np.asarray(wavs[0], dtype=np.float32).reshape(-1), np.zeros(int(sr * pause), dtype=np.float32)]
        return speichern(pfad, np.concatenate(teile[:-1]), sr)


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "entwerfen":
        entwerfen()
    elif len(sys.argv) == 4 and sys.argv[1] == "waehlen":
        waehlen(sys.argv[2], sys.argv[3])
    else:
        print(__doc__)

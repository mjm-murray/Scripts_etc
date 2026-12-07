#!/usr/bin/env python3
"""
Transcribe a meeting recording with speaker labels, using OpenAI Whisper.

Record with meeting-recorder.html in "Stereo" mode: your microphone is on the
left channel and the meeting audio is on the right. This script transcribes
each channel separately, so:

    left channel  -> "Me"
    right channel -> "Them"            (default)
                  -> "Speaker 1/2/3"   (with --diarize)

Setup (no accounts or tokens needed)
    pip install -U openai-whisper
    pip install speechbrain            # only for --diarize
ffmpeg must be on your PATH (openai-whisper already needs it).

Examples
    python transcribe_meeting.py meeting-2026-11-30_1400.mp3
    python transcribe_meeting.py meeting.mp3 --model medium.en
    python transcribe_meeting.py meeting.mp3 --diarize --num-speakers 3

--diarize tells the remote participants apart by voice, using a small
speaker-recognition model that downloads once (about 80 MB, no login). It runs
entirely on your computer. It is less accurate than pyannote, so give
--num-speakers if you know it.

Optional, more accurate: --diarizer pyannote
    pip install pyannote.audio
    1. Create a free Hugging Face account, then Settings > Access Tokens >
       create a token of type "Read".
    2. While logged in, open BOTH pages below and accept their terms:
       https://huggingface.co/pyannote/speaker-diarization-3.1
       https://huggingface.co/pyannote/segmentation-3.0
    3. Set the token:  export HF_TOKEN=hf_...     (Windows cmd: set HF_TOKEN=hf_...)
Each person needs their own token. Never share or commit a token.
"""

import argparse
import os
import subprocess
import sys
import tempfile


# ---------------------------------------------------------------- audio helpers
def channel_count(path):
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=channels", "-of", "csv=p=0", path],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        return int(out)
    except (OSError, subprocess.CalledProcessError, ValueError):
        return 1


def extract(src, dst, channel=None):
    """Write a 16 kHz mono WAV of one channel (0 = left, 1 = right) or the whole file."""
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", src]
    if channel is not None:
        cmd += ["-af", f"pan=mono|c0=c{channel}"]
    cmd += ["-ar", "16000", "-ac", "1", dst]
    subprocess.run(cmd, check=True)


# ---------------------------------------------------------------- transcription
def transcribe(model, wav, language):
    result = model.transcribe(
        wav,
        language=language,
        condition_on_previous_text=False,  # reduces repeated/hallucinated text
        verbose=None,
    )
    segments = []
    for s in result["segments"]:
        text = s["text"].strip()
        if not text:
            continue
        # Drop segments Whisper itself thinks are silence or noise.
        if s.get("no_speech_prob", 0) > 0.6 and s.get("avg_logprob", 0) < -1.0:
            continue
        segments.append({"start": s["start"], "end": s["end"], "text": text})
    return segments


# ---------------------------------------------------------------- diarization
def diarize(wav, token, model_name, num_speakers):
    """Return a list of (start, end, speaker_label) turns."""
    try:
        from pyannote.audio import Pipeline
    except ImportError:
        sys.exit("pyannote.audio is not installed. Run: pip install pyannote.audio")

    if not token:
        sys.exit("Speaker separation needs a Hugging Face token. Set HF_TOKEN (see the top of this script).")

    try:
        pipeline = Pipeline.from_pretrained(model_name, token=token)
    except TypeError:  # older pyannote versions
        pipeline = Pipeline.from_pretrained(model_name, use_auth_token=token)
    if pipeline is None:
        sys.exit(f"Could not load {model_name}. Accept its terms on huggingface.co and check your token.")

    try:
        import torch
        if torch.cuda.is_available():
            pipeline.to(torch.device("cuda"))
    except ImportError:
        pass

    kwargs = {"num_speakers": num_speakers} if num_speakers else {}
    output = pipeline(wav, **kwargs)
    annotation = getattr(output, "speaker_diarization", output)  # newer versions wrap the result
    return [(t.start, t.end, spk) for t, _, spk in annotation.itertracks(yield_label=True)]


def speaker_for(segment, turns):
    """Pick the diarized speaker who overlaps this segment the most."""
    overlap = {}
    for start, end, spk in turns:
        o = min(segment["end"], end) - max(segment["start"], start)
        if o > 0:
            overlap[spk] = overlap.get(spk, 0) + o
    if overlap:
        return max(overlap, key=overlap.get)
    # No overlap: use the nearest turn.
    mid = (segment["start"] + segment["end"]) / 2
    nearest = min(turns, key=lambda t: min(abs(t[0] - mid), abs(t[1] - mid)))
    return nearest[2]


def number_speakers(segments):
    """Rename raw labels (SPEAKER_00...) to Speaker 1, 2, 3 in order of first appearance."""
    names = {}
    for seg in sorted(segments, key=lambda s: s["start"]):
        raw = seg.get("raw")
        if raw is not None and raw not in names:
            names[raw] = f"Speaker {len(names) + 1}"
    for seg in segments:
        if seg.get("raw") is not None:
            seg["speaker"] = names[seg["raw"]]


def load_embedder():
    """Load the SpeechBrain ECAPA speaker model (public, no login needed)."""
    try:
        import torch
        try:
            from speechbrain.inference.speaker import EncoderClassifier
        except ImportError:  # older speechbrain
            from speechbrain.pretrained import EncoderClassifier
    except ImportError:
        sys.exit("speechbrain is not installed. Run: pip install speechbrain")

    savedir = os.path.join(os.path.expanduser("~"), ".cache", "meeting-transcribe", "ecapa")
    kwargs = {"run_opts": {"device": "cuda" if torch.cuda.is_available() else "cpu"}}
    try:  # copying avoids a symlink permission error on Windows
        from speechbrain.utils.fetching import LocalStrategy
        kwargs["local_strategy"] = LocalStrategy.COPY
    except ImportError:
        pass
    try:
        clf = EncoderClassifier.from_hparams(source="speechbrain/spkrec-ecapa-voxceleb", savedir=savedir, **kwargs)
    except TypeError:
        kwargs.pop("local_strategy", None)
        clf = EncoderClassifier.from_hparams(source="speechbrain/spkrec-ecapa-voxceleb", savedir=savedir, **kwargs)
    return clf, torch


def embed_segments(wav_path, segments, min_sec=1.0):
    """Voice embedding for each segment long enough to be reliable. Returns (matrix, segment indexes)."""
    import numpy as np
    import whisper
    audio = whisper.load_audio(wav_path)  # float32, 16 kHz mono
    clf, torch = load_embedder()
    embs, idx = [], []
    for i, seg in enumerate(segments):
        chunk = audio[int(seg["start"] * 16000):int(seg["end"] * 16000)]
        if len(chunk) < min_sec * 16000:
            continue
        with torch.no_grad():
            e = clf.encode_batch(torch.from_numpy(chunk).unsqueeze(0)).squeeze().cpu().numpy()
        embs.append(e)
        idx.append(i)
    return (np.array(embs) if embs else np.empty((0, 0))), idx


def cluster_embeddings(emb, num_speakers=None, threshold=0.6):
    """Group voice embeddings into speakers. Returns one cluster number per row."""
    n = len(emb)
    if n == 0:
        return []
    if n == 1:
        return [1]
    from scipy.cluster.hierarchy import fcluster, linkage
    tree = linkage(emb, method="average", metric="cosine")
    if num_speakers:
        labels = fcluster(tree, t=num_speakers, criterion="maxclust")
    else:
        labels = fcluster(tree, t=threshold, criterion="distance")
    return [int(x) for x in labels]


def assign_by_voice(segments, wav_path, num_speakers=None, threshold=0.6, embed=embed_segments):
    """Label segments by clustering voices. Segments too short to embed copy their nearest neighbour in time."""
    emb, idx = embed(wav_path, segments)
    labels = cluster_embeddings(emb, num_speakers, threshold)
    if not labels:
        for seg in segments:
            seg["raw"] = None
        return
    for i, lab in zip(idx, labels):
        segments[i]["raw"] = lab
    for i, seg in enumerate(segments):
        if i in idx:
            continue
        mid = (seg["start"] + seg["end"]) / 2
        nearest = min(idx, key=lambda j: abs((segments[j]["start"] + segments[j]["end"]) / 2 - mid))
        seg["raw"] = segments[nearest]["raw"]


def label_speakers(segments, wav_path, args):
    for seg in segments:
        seg["speaker"] = args.them
    if args.diarizer == "pyannote":
        turns = diarize(wav_path, os.environ.get("HF_TOKEN"), args.diar_model, args.num_speakers)
        for seg in segments:
            seg["raw"] = speaker_for(seg, turns) if turns else None
    else:
        assign_by_voice(segments, wav_path, args.num_speakers, args.speaker_threshold)
    number_speakers(segments)


# ---------------------------------------------------------------- output
def stamp(sec):
    sec = int(sec)
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def merge_lines(segments, max_gap=2.0):
    """Join consecutive segments by the same speaker when they are close together."""
    lines = []
    for seg in sorted(segments, key=lambda s: s["start"]):
        last = lines[-1] if lines else None
        if last and last["speaker"] == seg["speaker"] and seg["start"] - last["end"] <= max_gap:
            last["text"] += " " + seg["text"]
            last["end"] = seg["end"]
        else:
            lines.append(dict(seg))
    return lines


def format_transcript(segments):
    out = []
    for ln in merge_lines(segments):
        label = f"{ln['speaker']}: " if ln["speaker"] else ""
        out.append(f"[{stamp(ln['start'])}] {label}{ln['text']}")
    return "\n\n".join(out) + "\n"


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Transcribe a meeting recording with speaker labels.")
    ap.add_argument("audio", help="MP3 (or other audio) file; stereo from meeting-recorder.html works best")
    ap.add_argument("--model", default="small.en",
                    help="Whisper model: tiny, base, small, medium, large (add .en for English-only). Default small.en")
    ap.add_argument("--language", default=None, help="Language code, e.g. en. Default: auto-detect")
    ap.add_argument("--me", default="Me", help='Label for the left (microphone) channel. Default "Me"')
    ap.add_argument("--them", default="Them", help='Label for the right (meeting) channel when not using --diarize')
    ap.add_argument("--diarize", action="store_true", help="Split the meeting channel into Speaker 1, 2, 3... by voice")
    ap.add_argument("--num-speakers", type=int, default=None, help="Number of remote speakers, if you know it (improves --diarize)")
    ap.add_argument("--diarizer", choices=["speechbrain", "pyannote"], default="speechbrain",
                    help="Voice model for --diarize. speechbrain needs no account (default); pyannote is more accurate but needs a Hugging Face token")
    ap.add_argument("--speaker-threshold", type=float, default=0.6,
                    help="speechbrain only: lower splits voices into more speakers, higher merges them. Default 0.6")
    ap.add_argument("--diar-model", default="pyannote/speaker-diarization-3.1", help="pyannote pipeline name")
    ap.add_argument("-o", "--output", default=None, help="Output .txt path. Default: next to the audio file")
    args = ap.parse_args()

    if not os.path.isfile(args.audio):
        sys.exit(f"File not found: {args.audio}")
    out_path = args.output or os.path.splitext(args.audio)[0] + ".txt"

    try:
        import whisper
    except ImportError:
        sys.exit("openai-whisper is not installed. Run: pip install -U openai-whisper")

    channels = channel_count(args.audio)
    print(f"Loading Whisper model '{args.model}'...")
    model = whisper.load_model(args.model)

    segments = []
    with tempfile.TemporaryDirectory() as tmp:
        if channels >= 2:
            left, right = os.path.join(tmp, "me.wav"), os.path.join(tmp, "them.wav")
            extract(args.audio, left, 0)
            extract(args.audio, right, 1)

            print("Transcribing your channel...")
            for s in transcribe(model, left, args.language):
                s["speaker"] = args.me
                segments.append(s)

            print("Transcribing the meeting channel...")
            them = transcribe(model, right, args.language)
            if args.diarize and them:
                print("Identifying speakers...")
                label_speakers(them, right, args)
            else:
                for s in them:
                    s["speaker"] = args.them
            segments += them
        else:
            print("Mono file: transcribing without Me/Them labels.")
            wav = os.path.join(tmp, "all.wav")
            extract(args.audio, wav)
            mono = transcribe(model, wav, args.language)
            if args.diarize and mono:
                print("Identifying speakers...")
                args.them = None  # no channel label in a mono file
                label_speakers(mono, wav, args)
            else:
                for s in mono:
                    s["speaker"] = None
            segments += mono

    if not segments:
        sys.exit("No speech was detected in this recording.")

    text = format_transcript(segments)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"\nSaved transcript: {out_path}")

    # Help the user work out who "Speaker N" is: show each one's first line.
    if args.diarize:
        seen = {}
        for ln in merge_lines(segments):
            if ln["speaker"] and ln["speaker"].startswith("Speaker ") and ln["speaker"] not in seen:
                seen[ln["speaker"]] = ln
        if seen:
            print("\nFirst thing each speaker said (use find and replace to swap in real names):")
            for name, ln in seen.items():
                snippet = ln["text"][:90] + ("..." if len(ln["text"]) > 90 else "")
                print(f"  {name} [{stamp(ln['start'])}]: {snippet}")


if __name__ == "__main__":
    main()

# ruff: noqa: E501  (one-off experiment scripts)
"""Run 014: a DeBERTa-v2 tokenizer from a SentencePiece `spm.model` without the `sentencepiece` or
`protobuf` packages (not installed in this venv). Reads the pieces and scores from the protobuf by
hand (ModelProto field 1 = SentencePiece {1 piece, 2 score, 3 type}) and builds transformers'
own `DebertaV2Tokenizer(vocab=...)`, as its converter would.

usage: <venv>/python spm_vocab.py check     builds sileod's tokenizer this way and compares it
                                            with its published tokenizer.json on run 014's texts
       <venv>/python spm_vocab.py build     writes out/tok-deberta-v2-xxlarge-mnli/
"""

import struct
import sys
from pathlib import Path

from common import OUT, read_jsonl
from transformers import AutoTokenizer
from transformers.models.deberta_v2.tokenization_deberta_v2 import DebertaV2Tokenizer


def _varint(b: bytes, i: int) -> tuple[int, int]:
    v = shift = 0
    while True:
        x = b[i]
        i += 1
        v |= (x & 0x7F) << shift
        shift += 7
        if not x & 0x80:
            return v, i


def _fields(b: bytes):
    i = 0
    while i < len(b):
        key, i = _varint(b, i)
        num, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(b, i)
        elif wt == 1:
            v, i = b[i : i + 8], i + 8
        elif wt == 2:
            n, i = _varint(b, i)
            v, i = b[i : i + n], i + n
        elif wt == 5:
            v, i = b[i : i + 4], i + 4
        else:
            raise ValueError(f"wire type {wt}")
        yield num, wt, v


def spm_vocab(path: Path) -> list[tuple[str, float]]:
    vocab = []
    for num, _, v in _fields(path.read_bytes()):
        if num != 1:
            continue
        piece, score = "", 0.0
        for n, wt, x in _fields(v):
            if n == 1:
                piece = x.decode("utf-8")
            elif n == 2 and wt == 5:
                score = struct.unpack("<f", x)[0]
        vocab.append((piece, score))
    return vocab


def snapshot(repo: str, rev: str) -> Path:
    from huggingface_hub import snapshot_download

    return Path(snapshot_download(repo, revision=rev, local_files_only=True))


def from_spm(path: Path) -> DebertaV2Tokenizer:
    return DebertaV2Tokenizer(vocab=spm_vocab(path), do_lower_case=False)


def texts() -> list[tuple[str, str]]:
    out = []
    for name in ("l2-selfcheck-pairs.jsonl",):
        out += [(r["premise"], r["hypothesis"]) for r in read_jsonl(OUT / name)]
    for name in ("k2-syn.jsonl",):
        out += [(r["fact_sentence"], r["claim_text"]) for r in read_jsonl(OUT / name)]
    return out


if __name__ == "__main__":
    if sys.argv[1] == "check":
        d = snapshot(
            "sileod/deberta-v3-large-tasksource-nli", "212de447184bda8fb9415a2e5697846864ddf304"
        )
        ref = AutoTokenizer.from_pretrained(str(d))
        mine = from_spm(d / "spm.model")
        pairs = texts()
        diff = 0
        for p, h in pairs:
            a = ref(p, h, truncation="only_first", max_length=512)["input_ids"]
            b = mine(p, h, truncation="only_first", max_length=512)["input_ids"]
            if a != b:
                diff += 1
                if diff <= 3:
                    print(
                        "DIFF",
                        ref.convert_ids_to_tokens(a)[:40],
                        mine.convert_ids_to_tokens(b)[:40],
                        sep="\n",
                    )
        print(
            f"{len(spm_vocab(d / 'spm.model'))} pieces; {diff}/{len(pairs)} pairs tokenized differently"
        )
    else:
        d = snapshot(
            "microsoft/deberta-v2-xxlarge-mnli", "8f8b43ddfc6f5e93a7abd1d1506d606b080a4c06"
        )
        tok = from_spm(d / "spm.model")
        tok.save_pretrained(OUT / "tok-deberta-v2-xxlarge-mnli")
        print(
            len(tok),
            tok.convert_ids_to_tokens(tok("The default is None.", "It is 3.")["input_ids"]),
        )

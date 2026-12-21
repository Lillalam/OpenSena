"""Tests für sdm_linux/prompts.py (.idx-Kopf, PCM, IMA-ADPCM, WAV)."""

import io
import math
import os
import sys
import unittest
import wave

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from sdm_linux import prompts  # noqa: E402


def _sine(n, freq=440, rate=8000, amp=12000):
    return [int(amp * math.sin(2 * math.pi * freq * i / rate)) for i in range(n)]


class TestIdxHeader(unittest.TestCase):
    def test_parse_real_vector(self):
        # Echtes headset_prompts/0.idx aus layne11/csr8670_adk4_1:
        raw = bytes.fromhex("020000000000000d48011f40")
        h = prompts.PromptHeader.parse(raw)
        self.assertEqual(h.marker, 0x02)
        self.assertEqual(h.index, 0)
        self.assertFalse(h.stereo)
        self.assertEqual(h.size, 0x0D48)          # 3400 Byte
        self.assertEqual(h.codec, prompts.CODEC_IMA_ADPCM)
        self.assertEqual(h.rate, 8000)
        self.assertEqual(h.channels, 1)
        self.assertEqual(h.codec_name, "ima_adpcm")

    def test_parse_second_vector(self):
        # headset_prompts/6.idx: index 6, size 0x1b1c, adpcm, 8000 Hz
        raw = bytes.fromhex("020006000000001b1c011f40")
        h = prompts.PromptHeader.parse(raw)
        self.assertEqual(h.index, 6)
        self.assertEqual(h.size, 0x1B1C)
        self.assertEqual(h.rate, 8000)

    def test_roundtrip(self):
        h = prompts.PromptHeader(size=12345, codec=prompts.CODEC_PCM,
                                 rate=16000, stereo=True, index=7)
        raw = h.to_bytes()
        self.assertEqual(len(raw), prompts.IDX_SIZE)
        h2 = prompts.PromptHeader.parse(raw)
        self.assertEqual((h2.size, h2.codec, h2.rate, h2.stereo, h2.index),
                         (12345, prompts.CODEC_PCM, 16000, True, 7))

    def test_too_short(self):
        with self.assertRaises(prompts.PromptError):
            prompts.PromptHeader.parse(b"\x00" * 8)


class TestAdpcm(unittest.TestCase):
    def test_zeros_decode_to_silence(self):
        samples, state = prompts.adpcm_decode(b"\x00" * 16)
        self.assertEqual(samples, [0] * 32)
        self.assertEqual(state[0], 0)  # valpred bleibt 0

    def test_silence_encodes_to_zero_bytes(self):
        payload, _ = prompts.adpcm_encode([0] * 32)
        self.assertEqual(payload, b"\x00" * 16)

    def test_nibble_order_high_first(self):
        # Erstes Sample muss aus dem High-Nibble kommen: ein Byte 0x40 -> Nibbles 4,0.
        s40, _ = prompts.adpcm_decode(b"\x40")
        s04, _ = prompts.adpcm_decode(b"\x04")
        self.assertNotEqual(s40, s04)
        # Nibble 4 bei index0: vpdiff = (7>>3) + 7 = 7, kein Vorzeichen -> +7.
        self.assertEqual(s40[0], 7)

    def test_encode_decode_idempotent(self):
        # Der Decoder reproduziert exakt den Pfad, den der Encoder verfolgt hat:
        # Nach einmaligem Round-Trip ist eine erneute Kodierung byteidentisch.
        sig = _sine(2000)
        e1, _ = prompts.adpcm_encode(sig)
        d1, _ = prompts.adpcm_decode(e1)
        e2, _ = prompts.adpcm_encode(d1)
        self.assertEqual(e1, e2)

    def test_decode_len_matches(self):
        payload = bytes(range(0, 32))
        samples, _ = prompts.adpcm_decode(payload)
        self.assertEqual(len(samples), 2 * len(payload))

    def test_odd_sample_count_pads_low_nibble(self):
        payload, _ = prompts.adpcm_encode(_sine(5))  # ungerade
        self.assertEqual(len(payload), 3)            # ceil(5/2)
        # letztes Low-Nibble ist 0
        self.assertEqual(payload[-1] & 0x0F, 0)

    def test_state_continuation(self):
        sig = _sine(400)
        # In einem Rutsch vs. in zwei Stücken mit fortgeführtem Zustand -> gleich.
        whole, _ = prompts.adpcm_encode(sig)
        part1, st = prompts.adpcm_encode(sig[:200])
        part2, _ = prompts.adpcm_encode(sig[200:], st)
        # part1 hat gerade Sample-Zahl (200) -> keine danglende Nibble.
        self.assertEqual(whole, part1 + part2)


class TestPcm(unittest.TestCase):
    def test_roundtrip_exact(self):
        samples = _sine(1000) + [-32768, 32767, 0, 1, -1]
        data = prompts.pcm_samples_to_bytes(samples)
        self.assertEqual(prompts.pcm_bytes_to_samples(data), samples)

    def test_clamp(self):
        data = prompts.pcm_samples_to_bytes([40000, -40000])
        self.assertEqual(prompts.pcm_bytes_to_samples(data), [32767, -32768])


class TestHighLevel(unittest.TestCase):
    def test_pcm_decode_via_header(self):
        samples = _sine(300)
        payload = prompts.encode_from_samples(samples, prompts.CODEC_PCM)
        h = prompts.PromptHeader(size=len(payload), codec=prompts.CODEC_PCM, rate=8000)
        self.assertEqual(prompts.decode_to_samples(payload, h), samples)

    def test_adpcm_decode_via_header_idempotent(self):
        samples = _sine(1500)
        payload = prompts.encode_from_samples(samples, prompts.CODEC_IMA_ADPCM)
        self.assertEqual(len(payload) % 2, 0)  # .prm ist gerade
        h = prompts.PromptHeader(size=len(payload), codec=prompts.CODEC_IMA_ADPCM, rate=8000)
        decoded = prompts.decode_to_samples(payload, h)
        re_payload = prompts.encode_from_samples(decoded, prompts.CODEC_IMA_ADPCM)
        self.assertEqual(payload, re_payload)

    def test_sbc_not_implemented(self):
        h = prompts.PromptHeader(size=4, codec=prompts.CODEC_SBC, rate=8000)
        with self.assertRaises(NotImplementedError):
            prompts.decode_to_samples(b"\x00\x00\x00\x00", h)

    def test_tone_has_no_payload(self):
        h = prompts.PromptHeader(size=0, codec=prompts.CODEC_TONE, rate=8000)
        with self.assertRaises(prompts.PromptError):
            prompts.decode_to_samples(b"", h)


class TestWav(unittest.TestCase):
    def _make_wav_bytes(self, samples, rate=8000, channels=1):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(prompts.pcm_samples_to_bytes(samples))
        buf.seek(0)
        return buf

    def test_wav_to_prompt_pcm_roundtrip(self):
        samples = _sine(500)
        wav = self._make_wav_bytes(samples, rate=8000)
        payload, header = prompts.encode_wav_to_prompt(wav, prompts.CODEC_PCM)
        self.assertEqual(header.codec, prompts.CODEC_PCM)
        self.assertEqual(header.rate, 8000)
        self.assertEqual(header.size, len(payload))
        self.assertEqual(prompts.decode_to_samples(payload, header), samples)

    def test_wav_to_prompt_adpcm(self):
        samples = _sine(800)
        wav = self._make_wav_bytes(samples, rate=8000)
        payload, header = prompts.encode_wav_to_prompt(wav, prompts.CODEC_IMA_ADPCM)
        self.assertEqual(header.codec, prompts.CODEC_IMA_ADPCM)
        self.assertFalse(header.stereo)
        # Dekodieren und re-kodieren muss stabil sein.
        decoded = prompts.decode_to_samples(payload, header)
        self.assertEqual(payload, prompts.encode_from_samples(decoded, prompts.CODEC_IMA_ADPCM))

    def test_decode_to_wav_bytes_header(self):
        samples = _sine(256)
        payload = prompts.encode_from_samples(samples, prompts.CODEC_PCM)
        h = prompts.PromptHeader(size=len(payload), codec=prompts.CODEC_PCM,
                                 rate=16000, stereo=False)
        wav_bytes = prompts.decode_to_wav_bytes(payload, h)
        with wave.open(io.BytesIO(wav_bytes), "rb") as w:
            self.assertEqual(w.getframerate(), 16000)
            self.assertEqual(w.getnchannels(), 1)
            self.assertEqual(w.getsampwidth(), 2)
            self.assertEqual(w.getnframes(), 256)

    def test_stereo_downmix(self):
        # Zwei Kanäle (L=+amp, R=-amp) -> Downmix ~0.
        inter = []
        for _ in range(100):
            inter.extend([10000, -10000])
        wav = self._make_wav_bytes(inter, rate=8000, channels=2)
        payload, header = prompts.encode_wav_to_prompt(wav, prompts.CODEC_PCM, downmix=True)
        self.assertFalse(header.stereo)
        decoded = prompts.decode_to_samples(payload, header)
        self.assertEqual(len(decoded), 100)
        self.assertTrue(all(s == 0 for s in decoded))


if __name__ == "__main__":
    unittest.main()

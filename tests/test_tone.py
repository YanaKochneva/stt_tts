import unittest

import numpy as np

from stt_tts.engines.tone import to_tone_audio


class ToneAudioTests(unittest.TestCase):
    def test_conversion_to_eight_khz_preserves_duration_and_pcm_range(self):
        samples = np.zeros(16000, dtype=np.float32)
        result = to_tone_audio(samples)
        self.assertEqual((len(result), result.dtype), (8000, np.dtype("int32")))
        self.assertTrue(np.all(result == 0))

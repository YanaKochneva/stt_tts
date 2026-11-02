import unittest

import numpy as np

from stt_tts.engines.gigaam import segment_bounds


class GigaAMSegmentsTests(unittest.TestCase):
    def test_long_recording_has_no_gap_and_no_segment_exceeds_model_limit(self):
        samples = np.zeros(61 * 16000, dtype=np.float32)
        bounds = list(segment_bounds(samples))
        self.assertEqual(bounds[0][0], 0)
        self.assertEqual(bounds[-1][1], len(samples))
        self.assertTrue(all(right - left <= 24 * 16000 for left, right in bounds))
        self.assertTrue(all(previous[1] == current[0] for previous, current in zip(bounds, bounds[1:])))

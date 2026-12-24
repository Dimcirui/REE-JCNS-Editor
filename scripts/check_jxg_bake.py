"""Offline regression tests for the animation baker. Run with Python and NumPy."""
from collections import Counter
from pathlib import Path
import math
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'modules'))
from hashing.mmh3.pymmh3 import hashUTF16
import jxg_curve
import jxg_eval
import jxg_format
import jxg_nodes
from jxg_bake.graph import compile_graph, fit_curve, evaluate
from jxg_bake.motion import classify, closing_errors


class BakeTests(unittest.TestCase):
    def bake(self, channels, step, mode='loop', seconds=3., span=1.):
        blob = compile_graph(channels, mode, seconds, step, span)
        graph = jxg_format.read(blob)
        self.assertEqual(jxg_nodes.validate(graph), [])
        self.assertEqual(jxg_format.write(graph), blob)
        self.assertEqual(len(graph['roots']), len(channels))
        joints = {hashUTF16(name): (None, (0.,)*3, (1., 0., 0., 0.), (0.,)*3, (1., 0., 0., 0.))
                  for name, *_ in channels}
        n = len(next(iter(channels[0][-1].values()))) - 1
        frames = list(range(n + 1))
        if mode == 'pingpong':
            frames = frames[::-1] + frames[1:]
        for t, j in enumerate(frames):
            sk = jxg_eval.Skeleton(joints)
            result = jxg_eval.evaluate(graph, sk, seconds * t / (len(frames)-1))
            self.assertFalse(result.missing_joints or result.unsupported)
            for name, rotation, _, axes in channels:
                p, q = sk.local[hashUTF16(name)]
                xyz = np.zeros(3)
                for a, values in axes.items():
                    xyz[a] = values[j]
                if rotation:
                    ref = jxg_eval.compose(0, np.radians(xyz))
                    angle = 2 * math.acos(min(1., abs(np.dot(q, ref))))
                    self.assertLessEqual(math.degrees(angle), .0151)
                else:
                    self.assertLessEqual(np.linalg.norm(np.array(p)*100-xyz), .00901)
        return Counter(node['type'].split('.')[-1] for node in graph['nodes'])

    def test_shared_transforms_and_outlier(self):
        x = np.linspace(0., 1., 385)
        y = np.interp(x, [0., .125, .5, .75, 1.], [0., 7., -1., 3., 0.])
        noisy = y + .0004 * np.sin(13 * np.pi * x)
        spike = y.copy()
        spike[103] += .04  # Between the old quarter-frame samples.
        signals = [y, noisy, -y, y*.5+2, y-1., spike]
        nodes = self.bake([(f'joint{i}', False, False, {2: v}) for i, v in enumerate(signals)], 16)
        self.assertEqual(nodes['KeyFrameCurveNode'], 2)
        self.assertEqual(nodes['FloatMapNode'], 1)
        self.assertEqual(nodes['FloatMulNode'], 1)
        self.assertEqual(nodes['FloatAddNode'], 1)

    def test_offset_wrap_and_reverse(self):
        x = np.linspace(0., 1., 433)
        theta = -360*x + 12*np.sin(6*np.pi*x)
        payload, _ = fit_curve(theta, 12, 1., True, True, .015)
        self.assertEqual(jxg_curve.unpack(payload).before, 4)
        nodes = self.bake([('shaft', True, False, {2: theta}),
                           ('rim', True, False, {1: theta+.002*np.sin(2*np.pi*x)})], 12)
        self.assertEqual(nodes['KeyFrameCurveNode'], 1)

    def test_fractional_reflection_and_nonunit_span(self):
        x = np.linspace(0., 1., 865)
        y = np.cos(2*np.pi*(x-.1137))
        y = 4*y + 1.3*y**3
        payload, _ = fit_curve(y, 8, 7.2, False, True, .009)
        self.assertEqual(jxg_curve.unpack(payload).before, 2)
        self.bake([('wheel', False, False, {1: y})], 8, span=7.2)

    def test_pingpong_and_asymmetric_loop(self):
        x = np.linspace(0., 1., 257)
        self.bake([('slide', False, False, {1: x**3 * 8})], 8, 'pingpong')
        y = np.interp(x, [0., .128, .33, .6, .79, 1.], [0., -3., 21., 2., 2., 0.])
        self.bake([('wrist', True, False, {0: y, 1: y**2/10, 2: x*360}),
                   ('offset', False, False, {0: y, 1: y/8., 2: y*x})], 8)

    def test_analytic_and_fitted(self):
        x = np.linspace(0., 1., 193)
        nodes = self.bake([('fan', True, False, {0: -360*x}),
                           ('cam', False, False, {1: 7*np.cos(2*np.pi*x)}),
                           ('lever', False, False, {2: 60*x*(1-x)**2})], 8)
        self.assertGreaterEqual(nodes['CyclicalAngleNode'] + nodes['SawToothWaveNode'], 1)

    def test_dense_validation_and_short_last_segment(self):
        for step in (1, 4, 16):
            y = np.zeros(step*7+1)
            y[1], y[-2] = 1., -.5
            payload, _ = fit_curve(y, step, 1., False, True, .009)
            self.assertLessEqual(np.max(abs(evaluate(payload, np.linspace(0, 1, len(y))) - y)), .009)

    def test_follow_path_closure(self):
        raw = np.zeros((241, 1, 7))
        raw[:, 0, 3] = 1.
        raw[:, 0, 1] = np.sin(np.linspace(0., 2*np.pi, 241))
        # Palico Chainsword, Tooth_22. Opposite signs represent the same rotation.
        raw[-1, 0, 2] = 1.7881393432617188e-7
        half = 3.2610060125653682e-6
        raw[-1, 0, 3:5] = -np.cos(half), -np.sin(half)
        self.assertEqual(classify(raw, 1), ('loop', 240, 240))
        raw[-1, 0, 2] = 1e-5
        raw[-1, 0, 3:5] = -np.cos(9e-6), -np.sin(9e-6)
        self.assertEqual(classify(raw, 1), ('loop', 240, 240))
        raw[-1, 0, 2] = 1.1e-5
        self.assertIsNone(classify(raw, 1))

    def test_period_compares_subframes_to_first_cycle(self):
        # Three 3-frame cycles sampled twice per frame. Only a subframe differs.
        raw = np.zeros((19, 2, 7))
        raw[:, :, 3] = 1.
        raw[:, 0, 0] = [0, 1, 2, 3, 2, 1] * 3 + [0]
        for rotation in (False, True):
            for errors, period in [([0, 6e-6, 12e-6], 9),  # small steps accumulate
                                   ([0, 8e-6, -8e-6], 3)]:  # both match the first
                with self.subTest(rotation=rotation, errors=errors):
                    poses = raw.copy()
                    if rotation:
                        poses[1::6, 1, 3] = np.cos(errors)
                        poses[1::6, 1, 4] = np.sin(errors)
                    else:
                        poses[1::6, 1, 2] = errors
                    self.assertEqual(classify(poses, 2), ('loop', period, period))

    def test_period_and_reflection_tolerance(self):
        raw = np.zeros((7, 1, 7))
        raw[:, 0, 3] = 1.
        for motion, expected in [([0, 1, 2, 0, 1, 2, 0], ('loop', 3, 3)),
                                 ([0, 1, 2, 3, 2, 1, 0], ('pingpong', 6, 3))]:
            raw[:, 0, 0] = motion
            raw[1, 0, 2] = 9e-6
            raw[1, 0, 3:5] = -np.cos(9e-6), -np.sin(9e-6)
            self.assertEqual(classify(raw, 1), expected)
            raw[1, 0, 2] = 1.1e-5
            self.assertEqual(classify(raw, 1), ('loop', 6, 6))
            raw[1, 0, 2] = 0
            raw[1, 0, 3:5] = np.cos(1.1e-5), np.sin(1.1e-5)
            self.assertEqual(classify(raw, 1), ('loop', 6, 6))

    def test_open_rotation_and_worst_bones(self):
        raw = np.zeros((5, 2, 7))
        raw[:, :, 3] = 1.
        raw[-1, 1, 3:5] = np.cos(1.1e-5), np.sin(1.1e-5)
        self.assertIsNone(classify(raw, 1))
        raw[-1, 0, 1] = -.01
        position, rotation = closing_errors(raw)
        self.assertEqual((position.argmax(), rotation.argmax()), (0, 1))
        self.assertAlmostEqual(position.max(), .01)
        self.assertAlmostEqual(rotation.max(), 1.1e-5, places=12)

    def test_open_motion_rejected(self):
        raw = np.zeros((49, 2, 7))
        raw[:, :, 3] = 1.
        raw[-1, 0, 0] = .5
        self.assertIsNone(classify(raw, 16))


if __name__ == '__main__':
    unittest.main()

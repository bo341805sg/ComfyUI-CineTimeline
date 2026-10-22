import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('postprocess', Path(__file__).parents[1] / 'postprocess_nodes.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class NativeRoutingTests(unittest.TestCase):
    def test_keyframe_padding_is_non_mutating(self):
        import torch
        z=torch.arange(15).reshape(1,1,1,3,5)
        original=[[None,{'minimax_keyframes':[{'latent':z,'resolved_frame_index':0}]}]]
        result=m.CineH3ConditioningGrid().align(original)[0]
        padded=result[0][1]['minimax_keyframes'][0]['latent']
        self.assertEqual(tuple(padded.shape),(1,1,1,4,6))
        self.assertTrue(torch.equal(padded[...,:3,:5],z))
        self.assertEqual(tuple(original[0][1]['minimax_keyframes'][0]['latent'].shape),(1,1,1,3,5))

    def test_exact_resolution(self):
        self.assertEqual(m.CineNativeResolution().resolve(1296,720),(1296,720))
        for size in [(0,720),(1295,720),(1296,-16)]:
            with self.assertRaises(ValueError):m.CineNativeResolution().resolve(*size)

    def test_default_and_choices(self):
        choices, options = m.CinePostprocessMode.INPUT_TYPES()['required']['mode']
        self.assertEqual(options['default'], m.POSTPROCESS_NATIVE)
        self.assertNotIn(m.POSTPROCESS_RTX, choices)
        self.assertEqual(len(choices), 3)

    def test_lazy_routes(self):
        selector = m.CinePostprocessSelector()
        for mode, route in [(m.POSTPROCESS_NATIVE, 'rtx'), (m.POSTPROCESS_FLASH, 'flash'), (m.POSTPROCESS_H3, 'h3')]:
            names = [route + '_frames', route + '_audio']
            self.assertEqual(selector.check_lazy_status(mode), names)
            data = dict(zip(names, [object(), object()]))
            self.assertEqual(selector.check_lazy_status(mode, **data), [])
            self.assertEqual(selector.select(mode, **data), tuple(data.values()))

    def test_legacy_graph_unchanged(self):
        self.assertEqual(m.CinePostprocessMode().select(m.POSTPROCESS_RTX), (m.POSTPROCESS_RTX,))
        with self.assertRaises(ValueError):
            m.CinePostprocessSelector().check_lazy_status('unknown')


if __name__ == '__main__':
    unittest.main()

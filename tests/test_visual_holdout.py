import importlib.util
from pathlib import Path
import unittest
spec=importlib.util.spec_from_file_location('metrics',Path(__file__).parents[1]/'workbench/material_visual_metrics.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class HoldoutTests(unittest.TestCase):
    def setUp(self):
        self.samples=[{'id':str(i),'source_id':str(i//2)} for i in range(8)]
    def test_excludes_source_and_transitive_duplicates(self):
        r=m.holdout_plan(self.samples,[('1','2'),('3','4')],['0'])
        self.assertEqual(r['eligible_ids'],['6','7'])
        self.assertEqual(r['eligible_groups'],1)
    def test_without_exposure_retains_all(self):
        self.assertEqual(len(m.holdout_plan(self.samples,[],[])['eligible_ids']),8)
    def test_unknown_exposure_fails_closed(self):
        with self.assertRaises(ValueError):m.holdout_plan(self.samples,[],['absent'])
    def test_duplicate_ids_rejected(self):
        with self.assertRaises(ValueError):m.holdout_plan(self.samples+[self.samples[0]],[],[])
    def test_missing_source_not_independent(self):
        with self.assertRaises(ValueError):m.holdout_plan([{'id':'x'}],[],[])
    def test_unknown_duplicate_member_rejected(self):
        with self.assertRaises(ValueError):m.holdout_plan(self.samples,[('0','missing')],[])
    def test_stable_order_and_dedup_exposure(self):
        a=m.holdout_plan(self.samples,[],['0','0']);b=m.holdout_plan(self.samples[::-1],[],['0'])
        self.assertEqual(a['eligible_ids'],b['eligible_ids'])
        self.assertEqual(a['excluded_ids'],['0','1'])
    def test_no_change_to_inputs(self):
        import copy
        before=copy.deepcopy(self.samples);m.holdout_plan(self.samples,[],[])
        self.assertEqual(before,self.samples)
    def test_empty_result_is_not_accuracy(self):
        r=m.holdout_plan(self.samples,[],[str(i) for i in range(8)])
        self.assertEqual(r['eligible_ids'],[]);self.assertFalse(r['auto_approval'])
        self.assertNotIn('accuracy',r)

if __name__=='__main__':unittest.main()

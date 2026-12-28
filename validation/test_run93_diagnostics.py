import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from validation.run93_diagnostics import compare


class RunComparisonTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.original = Path(tmp.name)/"baseline"
        self.candidate = Path(tmp.name)/"candidate"
        for root in (self.original, self.candidate):
            root.mkdir()
            (root/"geometry.json").write_text(json.dumps(dict(flip_layers_x=[3])))
            (root/"state.json").write_text(json.dumps(dict(
                started_at="2026-12-28T12:00:00Z", ended_at="2026-12-28T12:00:04Z")))

    def write(self, directory, pairs):
        for key, rows in [("children", [p[0] for p in pairs]),
                          ("tracks", [p[1] for p in reversed(pairs)])]:
            (directory/(key+".jsonl")).write_text("".join(json.dumps(r)+"\n" for r in rows))

    def event(self, tf, version=0, reverse=False, change=False):
        ids = list(range(6))
        if reverse:
            ids.reverse()
        child = dict(run=93, tfID=tf, eventID=1, alignmentVersion=version,
                     hits=[dict(parentRecHitIndex=i+17, layer=i, nominalWindow=dict(relativeWindow=i%2)) for i in ids],
                     recHits=[dict(cellID=((3 if i==3 or i==5 else 0)+1)<<23,
                                   positionMM=[250+i*40, i, 1]) for i in ids])
        fitted = [0,1,2,3,4] if change else [0,1,2,3,5]
        record = dict(tfID=tf, eventID=1, alignmentDecisions=["outlier"],
                      resolvedTracks=[dict(hitIndices=[ids.index(i) for i in fitted], chi2=4, ndf=10)])
        return child,record

    def test_identical_reordered_and_changed(self):
        self.write(self.original,[self.event(1),self.event(2),self.event(3)])
        self.write(self.candidate,[self.event(2,1,change=True),self.event(1,1,reverse=True),self.event(4)])
        result = compare(self.original,self.candidate)
        self.assertEqual(result["shared_events"],2)
        self.assertEqual(result["candidate_only_events"],1)
        self.assertEqual(result["version_pairs"],{"v0->v1":2})
        self.assertEqual(result["resolved"]["kept"],1)
        self.assertEqual(result["resolved"]["new"],1)
        self.assertEqual(result["resolved"]["lost"],1)
        self.assertEqual(result["good"]["lost"],1)
        self.assertEqual(result["good"]["new"],0)
        self.assertEqual(result["candidate"]["wall_seconds"],4)
        self.assertEqual(compare(self.original,self.original)["good"]["kept"],3)

    def test_pulls_and_flipped_half(self):
        a,b = self.event(1)
        b["trackingDiagnostics"] = dict(attempts=[
            dict(direction="forward",status="tooFewMeasurements",states=[
                dict(cluster=i,residualMM=[.04,-.01], sigmaMM=[.01,.005], outlier=True)
                for i in (0,3)]),
            dict(direction="backward",status="accepted",states=[
                dict(cluster=i,residualMM=[.01,.03], sigmaMM=[.01,.005], outlier=False)
                for i in (5,0)])])
        self.write(self.original,[(a,b)])
        q = compare(self.original,self.original)["candidate"]["pulls"]
        self.assertEqual(q["crossing"]["same/loc0"]["mean"],4)
        self.assertEqual(q["crossing"]["cross/loc1"]["abs_gt_3"],2)
        self.assertEqual(q["selection"]["outlier/loc1"]["mean"],-2)
        self.assertEqual(q["window_span"]["1/loc0"]["n"],4)
        self.assertEqual(q["slope_mrad"]["20-50/loc0"]["n"],4)

    def test_unmatched_journals(self):
        self.write(self.original,[self.event(1)])
        self.write(self.candidate,[self.event(2)])
        with self.assertRaisesRegex(ValueError,"No common"):
            compare(self.original,self.candidate)
        (self.candidate/"tracks.jsonl").write_text("")
        with self.assertRaisesRegex(ValueError,"Missing track"):
            compare(self.original,self.candidate)

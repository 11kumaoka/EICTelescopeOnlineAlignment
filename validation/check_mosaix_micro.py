"""Probe DD4hep placement and check the resulting 72 ACTS surfaces at sub-µrad Rx."""
import argparse
from pathlib import Path

import numpy as np

from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix import geometry
from research_common import digest, write_json
from validation.check_mosaix_integrated import replay, injected, shifts, values, verify_output


def probe():
    import ROOT
    ROOT.gSystem.Load('libDDCore')
    ROOT.gInterpreter.Declare("""
#include <DD4hep/Volumes.h>
#include <DD4hep/MatrixHelpers.h>
#include <TGeoManager.h>
std::vector<double> probe_component(double angle) {
    dd4hep::Assembly a("direct"), b("via_volume"), s("sensor");
    dd4hep::Transform3D t(dd4hep::RotationZYX(angle,0,0), dd4hep::Position(1,2,3));
    auto direct = a.ptr()->AddNode(s.ptr(),1,dd4hep::detail::matrix::_transform(t));
    auto placed = b.placeVolume(s,t);
    return {direct->GetMatrix()->GetRotationMatrix()[3], placed.ptr()->GetMatrix()->GetRotationMatrix()[3]};
}
""")
    manager = ROOT.TGeoManager('test','test')
    return [[a, *ROOT.probe_component(a)] for a in
            (1.e-8, 2.524e-7, -2.524e-7, 9.e-7, 1.e-6, 2.e-6, np.pi-2.524e-7)]


def check(root):
    out = root/'micro'
    out.mkdir()
    # Replay the exact previously unrepresentable proposal (no diagnostic rounding).
    raw = read(Path('result/positive/strict/convergence.json'))['evidence'][0]['raw']
    configs = [{int(i):values(e) for i,e in raw.items()}]
    for sign in (1,-1):
        offsets = shifts(0,0,0,True)
        for i, angle in enumerate((1.e-8, 2.524e-7, 9.e-7, 1.e-6),1):
            offsets[i][2] = sign*angle
        configs.append(offsets)
    path = root/'ckf/hit.jsonl'
    sample = dict(run=42, count=2400, path=str(path), sha256=digest(path))
    stats = []
    for offsets in configs:
        folder, info = replay(out, sample, offsets, mxtf=True)
        geo = geometry(injected(offsets))
        entries = read(folder/'mille/v0.surfaces.json')['positions']
        diffs = []
        for p in entries:
            pose = geo.tile_pose(p['layer'],p['tile'])
            mat = np.asarray(p['transform'])
            diffs.append([np.max(abs(mat[:3,:3]-pose.rotation)), np.max(abs(mat[:3,3]-pose.translation))])
        if len(diffs) != 72 or np.max(diffs)>1.e-10:
            raise ValueError('Non-rigid placement')
        stats.append(dict(replay=info, max_rotation_position=np.max(diffs,axis=0).tolist()))
    write_json(out/'report.json',dict(cases=stats, podio=verify_output(out), probe=probe()))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    check(parser.parse_args().root.resolve())

"""CPU-only set geometry, source isolation and replay provenance tests."""
from copy import deepcopy
import json
import math
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from calibration.reconstruction import mosaix, set_replay as sr
from calibration.reconstruction.set_residuals import valid_residuals
from geometry.mosaix import Geometry, load_config
from geometry.transforms import rotation_exp
from research_common import REPO


def write_rows(path, rows):
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))


class SetReplayTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = load_config()
        self.mask = self.root / 'mask.json'
        self.mask.write_text('[]')
        self.source = self.root / 'original.jsonl'
        write_rows(self.source, [dict(timeframe_id=41, hits=[]),
                                 dict(timeframe_id=42, hits=[[i, 2, 73+i, 172+i, 1] for i in range(6)])])
        self.kwargs = dict(run_id='run-93-test', run_number=93, set_id=7, first_tf=41,
                           count=2, iteration=3, initial_id='from-5')

    def test_global_composition_flipped_and_asymmetric(self):
        self.config['flip_layers_x'] = [3]
        for tile in self.config['tile_poses']:
            tile['center_mm'][0] -= .15
        original = deepcopy(self.config)
        delta = [[0.] * 6 for _ in range(6)]
        delta[3] = [1.1, -.5, .4, .01, -.004, .003]
        first = sr.compose(self.config, delta)
        model = Geometry(first, pose='corrected')
        delta[3] = [2., .6, -.3, -.02, .006, .009]
        second = sr.compose(first, delta)
        self.assertEqual(self.config, original)
        self.assertEqual(len(second['updates']), 1)
        actual = Geometry(second, pose='corrected')
        pivot = tuple(sum(model.tile_pose(3, j).translation[k] for j in range(12))/12 for k in range(3))
        self.assertAlmostEqual(sr.layer_x_mm(second)[3], pivot[0] + 2.)
        for tile in range(12):
            target = model.tile_pose(3, tile).updated(rotation_exp(delta[3][3:]), delta[3][:3], pivot)
            for local in [(0., 0., 0.), (.7, -.4, 0.), (.3, .2, .1)]:
                self.assertLess(math.dist(target.apply(local), actual.tile_pose(3, tile).apply(local)), 1e-10)
        self.assertEqual(sr.geometry_hash(second), sr.geometry_hash(json.loads(json.dumps(second, sort_keys=True))))
        self.assertNotEqual(sr.geometry_hash(first), sr.geometry_hash(second))

    def test_large_translation_and_invalid_geometry(self):
        delta = [[0.] * 6 for _ in range(6)]
        delta[1] = [12., -15., 13., 0., 0., 0.]
        shifted = sr.compose(self.config, delta)
        self.assertEqual(Geometry(shifted, pose='corrected').layer_pose(1).translation, (312., -15., 13.))
        for invalid in ([0.]*5, [0., 51., 0., 0., 0., 0.], [0., 0., 0., math.nan, 0., 0.],
                        [-52., 0., 0., 0., 0., 0.]):
            delta[1] = invalid
            with self.assertRaises(ValueError):
                sr.compose(self.config, delta)
        with self.assertRaises(ValueError):
            sr.layer_x_mm(dict(self.config, updates=[{}, {}]))

    def test_fixed_and_inactive_layers_keep_exact_survey_pose(self):
        survey = dict(translation_mm=[0.1, .5, -.2], rotation_vector_rad=[.02, .006, -.002])
        original = dict(self.config, updates=[{'0': survey, '3': survey}])
        delta = [[0.] * 6 for _ in range(6)]
        delta[2][0] = .04
        moved = sr.compose(original, delta, target_layers=[1, 2, 4])
        self.assertEqual(moved['updates'][0]['0'], survey)
        self.assertEqual(moved['updates'][0]['3'], survey)
        self.assertNotIn('5', moved['updates'][0])
        self.assertNotIn('2', original['updates'][0])
        delta[3][1] = .003
        with self.assertRaisesRegex(ValueError, 'fixed or inactive'):
            sr.compose(original, delta, target_layers=[1, 2, 4])

    def test_slice_rejects_cross_set_data(self):
        for first_tf, count in ((40, 2), (41, 1), (41, 3)):
            with self.assertRaises(ValueError):
                sr._rebase(self.source, self.root / f'{first_tf}-{count}', first_tf, count)
        write_rows(self.source, [dict(timeframe_id=41, active_layer_mask=31, hits=[])])
        with self.assertRaises(ValueError):
            sr._rebase(self.source, self.root / 'five', 41, 1)

    def test_geometry_readout_and_tracking_masks_are_independent(self):
        for n in (4, 5, 6, 7):
            with self.subTest(n=n):
                geometry = dict(self.config, layer_x_mm=[220 + i*40 for i in range(n)])
                updates = [[0.] * 6 for _ in range(n)]
                updates[-1][0] = 1.
                moved = sr.compose(geometry, updates)
                self.assertEqual(sr.layer_x_mm(moved), geometry['layer_x_mm'][:-1] + [geometry['layer_x_mm'][-1]+1.])
                active = list(range(n)) if n < 7 else [0, 1, 2, 3, 4, 6]
                tracking = active if n < 7 else [1, 2, 3, 4, 6]
                readout_mask = sum(1 << i for i in active)
                tracking_mask = sum(1 << i for i in tracking)
                write_rows(self.source, [dict(timeframe_id=i, active_layer_mask=readout_mask, hits=[])
                                         for i in (41, 42)])
                config = dict(active_layers=active, tracking=dict(layers=tracking, recovery='1'),
                              alignment=dict(mode='xyzrxyz', fixed_layers=[tracking[0], tracking[-1]],
                                             min_layers=4, require_endpoints=n>4, max_outliers=int(n>4)))
                target = self.root/f'n-{n}'
                with patch.object(sr, 'reconstruct') as command, patch.object(sr, '_statistics', return_value={}):
                    sr.replay(target, self.source, geometry, self.mask, **self.kwargs, acquisition=config)
                args = command.call_args.kwargs
                self.assertEqual(args['layer_count'], n)
                self.assertIn(f'-PMosaixTimeframeSplitter:tracking_layer_mask={tracking_mask}', args['extra'])
                self.assertIn(f'-PMosaixTracking:MosaixAlignmentTrackSelection:requiredLayerMask={tracking_mask}',
                              args['extra'])
                if n != 6:
                    self.assertIn(f'-PMosaixSplitting:layerCount={n}', args['extra'])
                policy = json.loads((target/'alignment.json').read_text())
                self.assertEqual(policy['active_layers'], tracking)
                self.assertEqual(policy['target_layers'], tracking[1:-1])
                self.assertEqual(policy['fixed_layers'], [tracking[0], tracking[-1]])
                self.assertEqual('min_layers' in policy, n>4)

    def test_four_of_seven_accepts_only_valid_measurement_layers(self):
        from calibration.alignment import mosaix as alignment, versioned_pede
        policy = dict(active_layers=list(range(7)), fixed_layers=[], mode='xyzrxyz',
                      min_layers=4, require_endpoints=True, max_outliers=1)
        mapping = alignment.model(policy)

        def block(used):
            return [(0., 1., {1: 1.}, {800002+i*100: 1.}) for i in used for _ in range(2)]

        for used in ([0, 1, 3, 6], [0, 1, 3, 5, 6], [0, 1, 3, 4, 5, 6]):
            event = dict(used_layers=used, excluded_layers=[2])
            alignment.check_measurement_layers(event, block(used), mapping, policy)
            versioned_pede._check_rigid_rows(block(used), policy, mapping)
        for bad in ([0, 1, 6], [0, 1, 3, 5], [0, 1, 1, 6], [0, 3, 1, 6]):
            event = dict(used_layers=bad, excluded_layers=[2])
            with self.assertRaises(ValueError):
                alignment.check_measurement_layers(event, block(bad), mapping, policy)
            with self.assertRaises(ValueError):
                versioned_pede._check_rigid_rows(block(bad), policy, mapping)

    def test_stable_residuals_must_cover_all_installed_layers(self):
        from calibration.reconstruction.set_residuals import HIST_BINS, valid_residuals
        empty = dict(count=0, sum=0., sum_squares=0., bins=[0]*(HIST_BINS + 2))
        for n in (4, 5, 6, 7):
            data = dict(x=[empty]*n, y=[empty]*n)
            self.assertTrue(valid_residuals(data, layer_count=n))
            self.assertEqual(valid_residuals(data), n == 6)
            self.assertFalse(valid_residuals(dict(data, x=data['x'][:-1]), layer_count=n))

    def _journals(self, out):
        (out / 'mille').mkdir()
        (out / 'mille/v0.bin').write_bytes(b'test')
        mapping = [dict(surface=91+j, layer=j, tile=7 if j == 3 else 0) for j in range(6)]
        (out / 'mille/surfaces.json').write_text(json.dumps(mapping))
        track = dict(measurements=5, states=[dict(residualMM=[.003, -.004], surface=91+j) for j in [5,4,3,1,0]],
                     measurementChi2=[1., 1., 1., 2., 3.], chi2=8., ndf=4)
        # These measurements still count in the resolved sample. The two outliers do not.
        other = dict(measurements=4, states=[dict(residualMM=[.105, .012], surface=91+j)
                                            for j in [0, 2, 3, 5]], outlierIndices=[1, 4])
        rows = [dict(tfID=1, eventID=1, alignmentDecisions=['outlier'], resolvedTracks=[other], alignmentTracks=[]),
                dict(tfID=1, eventID=0, alignmentDecisions=['accepted'], resolvedTracks=[track], alignmentTracks=[track])]
        write_rows(out / 'tracks.jsonl', rows)
        write_rows(out / 'mille/events.jsonl', [dict(run=93, tf=1, event=i, version=0, sequence=1,
                                                    tracks=[] if i else [dict(record=0)]) for i in range(2)])
        return rows

    def test_diagnostic_mode_for_each_replay(self):
        for final, compact, expected in [(False, True, 'summary'), (True, True, 'sidecar'),
                                         (False, False, None), (True, False, None)]:
            acquisition = dict(monitoring=dict(compact_diagnostics=compact))
            with patch.object(sr, 'reconstruct', side_effect=InterruptedError) as cmd, \
                 self.assertRaises(InterruptedError):
                sr.replay(self.root/f"run-{final}-{compact}", self.source, self.config, self.mask,
                          **self.kwargs, final=final, calibration_id='cal-7', acquisition=acquisition)
            prefix = '-Pmosaix_tracking_audit:diagnostics='
            options = [s[len(prefix):] for s in cmd.call_args.kwargs['extra'] if s.startswith(prefix)]
            self.assertEqual(options, [expected] if expected else [])

    def test_trial_and_final_use_same_wire_and_configuration(self):
        original = self.source.read_bytes()

        def fake(build, provider, directory, stream, count, cut, **kw):
            local = stream.read_text().splitlines()
            self.assertEqual(local[-1], 'EOS 2')
            expected = [dict(json.loads(row), timeframe_id=i) for i, row in enumerate(original.splitlines())]
            self.assertEqual(list(map(json.loads, local[:-1])), expected)
            self.assertEqual((count, cut, kw['recovery'], kw['mxtf']), (2, 10_000., '1', True))
            self.assertEqual(kw['write_podio'], kw['child_audit'])
            self.assertIn('-PMosaixMille:versioned=0', kw['extra'])
            self.assertIn('-PMosaixTimeframeSplitter:max_residual=5.0', kw['extra'])
            self.assertFalse(any('mailbox' in opt for opt in kw['extra']))
            policy = json.loads((directory/'alignment.json').read_text())
            self.assertEqual((policy['mode'], policy['fixed_layers'], policy['max_outliers'],
                              policy['min_layers'], policy['require_endpoints']), ('xyzrxyz', [], 1, 5, True))
            self._journals(directory)

        with patch.object(sr, 'reconstruct', side_effect=fake), patch.object(sr.subprocess, 'run') as verify:
            def run(name, **extra):
                return sr.replay(self.root/name, self.source, self.config, self.mask,
                                 cut=10_000., **self.kwargs, **extra)

            result = run('trial')
            verify.assert_not_called()
            self.assertEqual((result['events'], result['resolved'], result['tracks']), (2, 2, 1))
            self.assertEqual(result['chi2_ndf'], 2.)
            self.assertEqual(result['mean_chi2'], 8.)
            self.assertEqual(result['layer_chi2'], [3., 2., None, 1., 1., 1.])
            self.assertAlmostEqual(result['residual_um'], math.sqrt(12.5))
            self.assertEqual(result['acts_ndf_sum'], 4)
            self.assertNotIn('stable_residuals', result)
            final = run('final', final=True, calibration_id='cal-7', status='STABLE')
            verify.assert_called_once()
            hist = final.pop('stable_residuals')
            self.assertEqual(result, final)
            self.assertTrue(valid_residuals(hist))
            for axis in hist.values():
                self.assertEqual([h['count'] for h in axis], [2, 1, 1, 2, 1, 2])
                for h in axis:
                    self.assertEqual(len(h['bins']), 402)
                    self.assertEqual(sum(h['bins']), h['count'])
            self.assertEqual(hist['x'][0]['bins'][0], 1)
            self.assertAlmostEqual(hist['x'][0]['sum'], -108.)
            self.assertAlmostEqual(hist['x'][0]['sum_squares'], 105.**2 + 3.**2)
            self.assertAlmostEqual(hist['y'][0]['sum'], 8.)
            for status in ('NOT_CONVERGED', 'INCOMPLETE', 'GEOMETRY_CONVERGED'):
                self.assertEqual(result, run(status, final=True, calibration_id='cal-7', status=status))
            verify.side_effect = sr.subprocess.CalledProcessError(1, 'verify')
            with self.assertRaisesRegex(RuntimeError, 'PODIO verification failed'):
                run('bad-root', final=True, calibration_id='cal-7', status='STABLE')
            with self.assertRaises(ValueError):
                run('trial')
            with self.assertRaises(ValueError):
                run('no-id', final=True)
        self.assertEqual(original, self.source.read_bytes())
        self.assertFalse(list(self.root.rglob('wire.jsonl')))
        self.assertFalse((self.root/'trial/provenance.json').exists())
        meta = json.loads((self.root/'final/provenance.json').read_text())
        self.assertEqual(meta['geometryHash'], sr.geometry_hash(self.config))
        self.assertEqual((meta['initialCalibrationID'], meta['appliedCalibrationID']), ('from-5', 'cal-7'))

    def test_six_measurements_and_custom_acquisition_parameters(self):
        acquisition = dict(
            integration_window_ps=25_000_000, clustering=False, max_raw_hits_per_tf=0,
            tracking=dict(beam_q_over_p=.25, recovery='seeds'), alignment=dict(min_layers=6),
            monitoring=dict(example_events=[[40, 0], [41, 1], [42, 0], [43, 0]]),
            unfolder=dict(search_time_ns=1200, min_track_hits=4, search_window_range=2,
                          event_identification='time', max_initial_slope=.2, max_residual=5.,
                          recovery_min_layers=3, min_coincident_layers=4))
        final = self.root/'custom'
        stats = dict(events=1, resolved=1, tracks=1, accepted_digest='example')
        with (patch.object(sr, 'reconstruct') as reconstruct, patch.object(sr, '_statistics', return_value=stats),
              patch.object(sr.subprocess, 'run')):
            sr.replay(final, self.source, self.config, self.mask, **self.kwargs, final=True,
                      calibration_id='cal-7', acquisition=acquisition, seed_mm=2.5, preferred_mm=.75)
        kwargs = reconstruct.call_args.kwargs
        self.assertEqual((kwargs['recovery'], kwargs['integration_window_ps']), ('seeds', 25_000_000))
        self.assertTrue(kwargs['enhanced_tracking'])
        options = kwargs['extra']
        self.assertIn('-PMosaixTimeframeSelection:max_raw_hits_per_tf=0', options)
        self.assertIn('-PMosaixSplitting:MosaixSeeds:beamQOverP=0.25', options)
        self.assertIn('-PMosaixSplitting:MosaixHitReconstruction:enableClustering=0', options)
        self.assertIn('-PMosaixSplitting:MosaixHitReconstruction:timeResolution=25000.0', options)
        for key, value in dict(acquisition['unfolder'], max_residual=2.5, preferred_seed_residual_mm=.75,
                               timeResolution_MOSAIX=25000.).items():
            self.assertIn(f'-PMosaixTimeframeSplitter:{key}={value}', options)
        self.assertNotIn('-PMosaixTimeframeSplitter:max_residual=5.0', options)
        self.assertEqual(acquisition['unfolder']['max_residual'], 5.)
        alignment = json.loads((final/'alignment.json').read_text())
        self.assertFalse({'min_layers', 'max_outliers', 'require_endpoints'} & alignment.keys())
        meta = json.loads((final/'provenance.json').read_text())
        self.assertEqual((meta['shortSeeds'], meta['tileRetry'], meta['integrationWindowPs']), (True, False, 25_000_000))
        self.assertNotIn('exampleEvents', meta)
        self.assertEqual(json.loads((final/'set.json').read_text())['exampleEvents'], [[41, 1], [42, 0]])

    def test_native_replay_matches_acquisition_selection(self):
        from calibration import mosaix_run_control as rc
        config = json.loads((REPO/'calibration/config/mosaix_run_example.json').read_text())
        config.update(run_number=93, integration_window_ps=25_000_500, clustering=False,
                      max_raw_hits_per_tf=876, pixel_mask_file=str(self.mask),
                      output_directory=str(self.root/'runs'))
        config['tracking'].update(chi2_cut_off=42., beam_q_over_p=-.125, recovery='seeds')
        config['unfolder'].update(max_residual=2., preferred_seed_residual_mm=.75,
                                  search_time_ns=27500, max_initial_slope=.1)
        config['alignment'].update(min_layers=5, require_endpoints=True, max_outliers=1,
                                   mode='xyzrxyz', fixed_layers=[])
        (self.root/'run.json').write_text(json.dumps(config))
        manifest = rc.configure(self.root/'run.json')['manifest']
        live = self.root/'runs'/manifest['run_id']
        trial = (self.root/'trial').resolve()
        with (patch.object(mosaix, 'environment', return_value={}),
              patch.object(mosaix.subprocess, 'Popen', side_effect=InterruptedError) as launch,
              self.assertRaises(InterruptedError)):
            sr.replay(trial, self.source, self.config, live/'pixel_mask.json', **self.kwargs,
                      acquisition=manifest['config'], seed_mm=2., preferred_mm=.75, cut=42.)
        self.assertEqual(launch.call_args.kwargs['env']['MOSAIX_RECOVERY_TRACKING'], 'seeds')
        flags = [arg[2:].split('=', 1) for arg in launch.call_args.args[0] if arg.startswith('-P')]
        replay = dict(flags)
        self.assertEqual(len(flags), len(replay), 'Duplicate JANA parameter')
        prefixes = ('MosaixTimeframe', 'MosaixSplitting:', 'MosaixTracking:', 'mosaix_seed_tracks',
                    'mosaix_split_timeframes', 'telescope_zmq_source:integration_window_ps')
        expected = {k: str(v) for k, v in manifest['parameters'].items() if k.startswith(prefixes)}
        # The two processes own separate files with the same alignment selection.
        expected['MosaixSplitting:alignmentConfig'] = str(trial/'alignment.json')
        self.assertEqual({k: v for k, v in replay.items() if k.startswith(prefixes)}, expected)
        self.assertEqual(json.loads((live/'alignment.json').read_text()),
                         json.loads((trial/'alignment.json').read_text()))
        self.assertEqual((manifest['parameters']['MosaixMille:versioned'], replay['MosaixMille:versioned']), (1, '0'))

    def test_residual_projection_uses_corrected_tile_and_layer(self):
        self.config['flip_layers_x'] = [3]
        delta = [[0.] * 6 for _ in range(6)]
        delta[3] = [1.1, -.5, .4, .01, -.004, .003]
        model = Geometry(sr.compose(self.config, delta), pose='corrected')
        self._journals(self.root)
        hist = sr._statistics(self.root, 2, 93, stable_model=model)['stable_residuals']
        pose = model.tile_pose(3, 7)
        # Transform two positions independently to check both projections and origin cancellation.
        hit = pose.apply((.503, .196, 0.))
        pred = pose.apply((.5, .2, 0.))
        second = pose.apply((.605, .212, 0.))
        for axis, i in [('x', 1), ('y', 2)]:
            projected = [1000 * (p[i] - pred[i]) for p in (hit, second)]
            self.assertAlmostEqual(hist[axis][3]['sum'], sum(projected))
            self.assertAlmostEqual(hist[axis][3]['sum_squares'], sum(v*v for v in projected))

    def test_stable_residuals_require_measurement_surfaces(self):
        rows = self._journals(self.root)
        rows[0]['resolvedTracks'][0]['states'][0]['surface'] = 100001
        write_rows(self.root/'tracks.jsonl', rows)
        with self.assertRaisesRegex(ValueError, 'Unknown stable track surface'):
            sr._statistics(self.root, 2, 93, stable_model=Geometry(self.config))

    def test_residual_bin_edges_and_flow(self):
        h = dict(count=0, sum=0., sum_squares=0., bins=[0] * 402)
        for sample in [-100.001, -100., -99.5, -.001, 0., 99.999, 100.]:
            sr._fill_residual(h, sample)
        self.assertEqual([i for i, count in enumerate(h['bins']) if count], [0, 1, 2, 200, 201, 400, 401])
        self.assertEqual(h['count'], 7)
        with self.assertRaises(ValueError):
            sr._fill_residual(h, float('nan'))

    def test_undefined_ndf_only_disables_the_ratio(self):
        rows = self._journals(self.root)
        rows[1]['alignmentTracks'][0]['ndf'] = 0
        write_rows(self.root / 'tracks.jsonl', rows)
        stats = sr._statistics(self.root, 2, 93, stable_model=Geometry(self.config))
        self.assertEqual(stats['tracks'], 1)
        self.assertEqual(stats['mean_chi2'], 8.)
        self.assertIsNone(stats['acts_ndf_sum'])
        self.assertIsNone(stats['chi2_ndf'])
        self.assertTrue(valid_residuals(stats['stable_residuals']))

    def test_stats_validate_journals_and_digest(self):
        rows = self._journals(self.root)
        def stats():
            return sr._statistics(self.root, 2, 93)
        original = stats()
        write_rows(self.root/'tracks.jsonl', reversed(rows))
        self.assertEqual(stats(), original)
        rows[1]['alignmentTracks'][0]['states'][0]['residualMM'][0] *= -1
        write_rows(self.root/'tracks.jsonl', rows)
        self.assertNotEqual(stats()['accepted_digest'], original['accepted_digest'])
        write_rows(self.root/'mille/events.jsonl', [])
        with self.assertRaises(ValueError):
            stats()

    def test_trial_native_command_without_root_or_mailbox(self):
        def ready(path, proc):
            endpoint = launch.call_args.args[0][-1].removeprefix('mosaix-mxtf-ack:')
            path.write_text(json.dumps(dict(schema='telescope-zmq-source-ready-v1', protocol='ack-v3',
                                           payload_encoding='mxtf-flatbuffers', flatbuffer_identifier='MXTF',
                                           advertised_endpoint=endpoint, run_number=93, integration_window_ps=25_000_000)))
            (self.root/'eos.json').write_text(json.dumps(dict(data_messages_emitted=2, eos_sequence=2)))

        with (patch.object(mosaix, 'environment', return_value={}),
              patch.object(mosaix, 'wait_ready', side_effect=ready),
              patch.object(mosaix.subprocess, 'Popen') as launch,
              patch.object(mosaix.subprocess, 'run')):
            launch.return_value.__enter__.return_value.wait.return_value = 0
            mosaix.reconstruct(self.root, self.root/'provider', self.root, self.source, 2, 10_000.,
                               mxtf=True, run_number=93, run_id='run-93-test', write_podio=False, recovery='1',
                               integration_window_ps=25_000_000)
        command = launch.call_args.args[0]
        self.assertEqual(launch.call_args.kwargs['env']['MOSAIX_RECOVERY_TRACKING'], '1')
        self.assertIn('-PMosaixTracking:MosaixCKF:Chi2CutOff=10000.0', command)
        self.assertIn('-Ptelescope_zmq_source:run_id=run-93-test', command)
        self.assertIn('-Ptelescope_zmq_source:alignment_first_sequence=2', command)
        self.assertIn('-Ptelescope_zmq_source:integration_window_ps=25000000', command)
        self.assertFalse(any('podio' in arg or 'mailbox' in arg for arg in command))

    def test_variant_does_not_leak_into_final_replay(self):
        with self.assertRaisesRegex(ValueError, 'cannot publish'):
            sr.replay(self.root/'unsafe', self.source, self.config, self.mask, **self.kwargs,
                      final=True, calibration_id='cal-7', tracking_variant=False)

    def test_readback_checks_every_parent_including_empty(self):
        rows = self._journals(self.root)
        spec = dict(firstTF=41, count=2, runNumber=93, sourceRunID='run-93-test', events=2,
                    trackSetID=7, initialCalibrationID='cal-5', appliedCalibrationID='cal-7',
                    geometryHash=sr.geometry_hash(self.config), alignmentIteration=3, alignmentStatus='STABLE')
        parents = [dict(tfID=i, inputSequence=i, run=93, alignmentVersion=0, children=2*i) for i in range(2)]
        write_rows(self.root/'parents.jsonl', parents)
        write_rows(self.root/'children.jsonl', reversed(rows))

        class Frame:
            def __init__(self, **extra):
                self.meta = dict(spec, run=93, tfID=1, inputSequence=1, alignmentVersion=0,
                                 originalTFID=42, **extra)

            def get_parameter(self, name):
                return spec['sourceRunID'] if name == 'MosaixRunID' else json.dumps(self.meta)

        frames = [Frame(eventID=i) for i in range(2)]
        with patch.object(sr, 'verify_frame') as check:
            with patch('visualization.mosaix.event_monitor.LIMIT', 1):
                self.assertEqual(len(sr._verify_frames(self.root, spec, frames)), 1)
                for tf, expected_count in ((1, 1), (42, 2)):
                    saved = sr._verify_frames(self.root, dict(spec, exampleEvents=[[tf, 0]]), frames)
                    self.assertEqual(len(saved), expected_count)
            check.reset_mock()
            offsets = sr._verify_frames(self.root, spec, frames)
            self.assertEqual(len(offsets), 2)
            with (self.root/'children.jsonl').open('rb') as journal:
                for i, (pos, _) in enumerate(offsets):
                    journal.seek(pos)
                    self.assertEqual(json.loads(journal.readline())['eventID'], i)
            self.assertEqual([item.args[2]['eventID'] for item in check.call_args_list], [0, 1])
            for bad in (frames[:1], frames * 2):
                with self.assertRaises(ValueError):
                    sr._verify_frames(self.root, spec, bad)
            for k, bad in [('geometryHash', 'bad'), ('originalTFID', 41), ('appliedCalibrationID', 'cal-8')]:
                frames[0].meta[k] = bad
                with self.assertRaises(ValueError):
                    sr._verify_frames(self.root, spec, frames)
                frames[0] = Frame(eventID=0)
            write_rows(self.root/'parents.jsonl', parents[1:])
            with self.assertRaises(ValueError):
                sr._verify_frames(self.root, spec, frames)

    def test_metadata_only_when_no_children(self):
        (self.root/'mille').mkdir()
        for name in ('tracks.jsonl', 'mille/events.jsonl', 'children.jsonl'):
            (self.root/name).touch()
        write_rows(self.root/'parents.jsonl', [dict(tfID=0, inputSequence=0, run=93, alignmentVersion=0, children=0)])
        data = sr._statistics(self.root, 1, 93)
        self.assertEqual((data['events'], data['tracks'], data['chi2_ndf'], data['residual_um']), (0, 0, None, None))
        sr._verify_frames(self.root, dict(runNumber=93, events=0, count=1), ())

    @unittest.skipUnless(shutil.which('eicrecon') and (REPO/'build/step1/streaming_zeromq/MosaixMxtfSender').exists()
                         and (REPO/'result/libalgorithms_tracking.so').exists(), 'Requires EIC runtime and built plugins')
    def test_eic_replay(self):
        trial = sr.replay(self.root/'trial', self.source, self.config, self.mask, **self.kwargs)
        self.assertGreater(trial['events'], 0)
        for event in (self.root/'trial/mille/events.jsonl').read_text().splitlines():
            for track in json.loads(event)['tracks']:
                self.assertEqual(len(track['cholesky_mm']), len(track['used_layers']))
                for a, b, c in track['cholesky_mm']:
                    self.assertTrue(a > 0 and c > 0 and math.isfinite(a + b + c))
        self.assertFalse((self.root/'trial/reconstructed.root').exists())
        final = sr.replay(self.root/'final', self.source, self.config, self.mask, **self.kwargs,
                          final=True, calibration_id='cal-7', status='STABLE')
        hist = final.pop('stable_residuals')
        self.assertEqual(trial, final)
        expected = sum(t['measurements'] for row in (self.root/'final/tracks.jsonl').read_text().splitlines()
                       for t in json.loads(row)['resolvedTracks'])
        for axis in hist.values():
            self.assertEqual(sum(h['count'] for h in axis), expected)
        self.assertTrue((self.root/'final/reconstructed.root').is_file())

"""Check the KEK preset on the nominal radial telescope using ROOT readback QA."""
import argparse
import json
import math
from pathlib import Path
import statistics


LIGHT_MM_PER_NS = 299.792458
LAYER_X_MM = range(250, 551, 50)


def check_kek_transport(report):
    """Check every primary, Gaussian transverse widths and time of flight."""
    events = report['event_details']
    count = len(events)
    if count != report['events'] or count < 100:
        raise ValueError('Supply at least 100 events from nominal radial telescope ROOT readback')

    horizontal, vertical = [], []
    layer_times = {float(x): [] for x in LAYER_X_MM}
    momentum_error = 0.
    for event in events:
        primaries = event['primaries']
        if len(primaries) != 1 or primaries[0]['pdg'] != 11:
            raise ValueError('Expected one primary electron per event')
        vertex = primaries[0]['vertex_mm']
        momentum = primaries[0]['momentum_GeV']
        if not all(map(math.isfinite, vertex + momentum)):
            raise ValueError('Expected finite primary position and momentum')
        if not math.isclose(vertex[0], 249., abs_tol=1e-7, rel_tol=0.):
            raise ValueError('Expected primary origin at Global X = 249 mm')
        error = math.dist(momentum, (2., 0., 0.))
        if error > 2e-6:
            raise ValueError(f'Expected parallel 2 GeV/c primary, observed {momentum}')
        momentum_error = max(momentum_error, error)
        horizontal.append(vertex[1])
        vertical.append(vertex[2])
        first_by_layer = {}
        for hits in event['hits'].values():
            for hit in hits:
                time = hit['time_ns']
                if not math.isfinite(time) or time < 0.:
                    raise ValueError('Expected finite, nonnegative hit times')
                hit_x = hit['position_mm'][0]
                layer_x = min(LAYER_X_MM, key=lambda x: abs(x - hit_x))
                if abs(hit_x - layer_x) <= 2.:
                    first_by_layer[layer_x] = min(first_by_layer.get(layer_x, time), time)
        for layer_x, time in first_by_layer.items():
            layer_times[layer_x].append(time)

    transverse = {}
    for axis, sample, sigma in [('horizontal', horizontal, 11.1), ('vertical', vertical, 4.9)]:
        mean = statistics.mean(sample)
        width = statistics.stdev(sample)
        mean_tolerance = 5 * sigma / math.sqrt(count)
        width_tolerance = 5 * sigma / math.sqrt(2 * (count - 1))
        if abs(mean) > mean_tolerance or abs(width - sigma) > width_tolerance:
            raise ValueError(f'{axis} beam center/width outside statistical tolerance: {mean}, {width} mm')
        central_fractions = {}
        for widths in (1, 2):
            fraction = sum(abs(value) <= widths * sigma for value in sample) / count
            expected = math.erf(widths / math.sqrt(2))
            tolerance = 5 * math.sqrt(expected * (1 - expected) / count)
            if abs(fraction - expected) > tolerance:
                raise ValueError(f'{axis} central fraction within {widths} sigma differs from Gaussian')
            central_fractions[f'{widths}_sigma'] = fraction
        transverse[axis] = {'center_mm': mean, 'sigma_mm': width,
            'mean_tolerance_mm': mean_tolerance, 'sigma_tolerance_mm': width_tolerance,
            'central_fractions': central_fractions}

    time_of_flight = {}
    for layer_x, times in layer_times.items():
        if not times:
            raise ValueError(f'No hits at layer Global X = {layer_x} mm')
        median = statistics.median(times)
        expected = (layer_x - 249.) / LIGHT_MM_PER_NS
        # The central surface is an approximation to the energy-deposit location.
        # Allow 0.02 ns for sensor thickness, flight path and recorded hit position.
        if median <= 0. or abs(median - expected) > 0.02:
            raise ValueError(f'Unexpected flight time at Global X = {layer_x} mm: {median} ns')
        time_of_flight[str(int(layer_x))] = {'events_with_hits': len(times),
            'median_first_hit_ns': median, 'nominal_flight_ns': expected}

    return {'events': count, 'pdg': 11, 'max_momentum_vector_error_GeV': momentum_error,
        'transverse': transverse, 'layer_time_of_flight': time_of_flight}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('qa', type=Path, help='simulation_qa.json produced by simulation.geant4')
    args = parser.parse_args()
    try:
        print(json.dumps(check_kek_transport(json.loads(args.qa.read_text())), indent=2))
    except (ValueError, OSError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()

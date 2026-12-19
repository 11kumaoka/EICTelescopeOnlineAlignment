"""Isolated 20 GeV rollback fixture. One fixed configuration throughout."""
import argparse
import json
from pathlib import Path
from types import SimpleNamespace

from calibration.alignment.mosaix import geometry
from calibration.alignment.mosaix_approval import read
from research_common import digest, write_json
from validation.check_mosaix_integrated import BUILD, DATA, injected
from validation.check_mosaix_lifecycle import exercise, verify


def test(root):
    high = read(DATA/'positive/high.json')
    source = DATA/'positive/digi/digitization_qa.json'
    if digest(source)!=high['source'] or high['profile']['momentum_gev']!=20:
        raise ValueError('Expected 20 GeV')
    inputs = root/'inputs'
    inputs.mkdir(parents=True)
    config = injected({0:[.003,-.003,.00015],5:[-.003,.003,-.00015]})
    write_json(inputs/'base.json',config)
    geometry(config).write_xml(inputs/'startup.xml',acts_metadata=True)
    pool = []
    for sample,role in zip(high['runs'][1:4],('quality','post','post'),strict=True):
        pool.append(dict(sample,role=role,stop=sample['first']+sample['count']))
    write_json(inputs/'samples.json',pool)
    from validation.check_mosaix_closure import frame
    events = read(source)['events']
    with (inputs/'probes.jsonl').open('x') as dst:
        for i in range(7200):
            j = i if i<2400 else i+13200
            if 6000<=i<6400:
                j -= 3400
            print(json.dumps(frame(i,events[j]['hits']),separators=(',',':')),file=dst)
        print('EOS 7200',file=dst)
    args = SimpleNamespace(build=BUILD,output=root/'test',root=root,mode='rollback',
                           reference_control=True,rx_mrad=0,short_post=False,stream_podio=False,
                           workers=4,monitor=False,mxtf=False)
    exercise(args)
    verify(args.output,True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    test(parser.parse_args().root.resolve())

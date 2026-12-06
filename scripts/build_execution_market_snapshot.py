"""Adapt an immutable market snapshot to session-aware research bars."""
import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from market_execution_inputs import build_market_inputs


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--market',required=True,type=Path)
    p.add_argument('--suspension',required=True,type=Path)
    p.add_argument('--factors',type=Path)
    p.add_argument('--references',type=Path)
    p.add_argument('--auctions',type=Path)
    p.add_argument('--output-dir',required=True,type=Path)
    a=p.parse_args()
    paths={k:v for k,v in dict(market=a.market,suspension=a.suspension,factors=a.factors,references=a.references,auctions=a.auctions).items() if v is not None}
    raw={k:path.read_bytes() for k,path in paths.items()}
    inputs={k:json.loads(value) for k,value in raw.items()}
    market=inputs['market']
    assert market.get('provenance')
    symbols=sorted({r['symbol'] for r in market['bars']+market.get('missing_bars',[])})
    result=build_market_inputs(market['calendar'],symbols,market['bars'],inputs['suspension'],
                              factors=inputs.get('factors',[]),references=inputs.get('references',[]),auctions=inputs.get('auctions',[]))
    result['schema_version']=2
    result['provenance']=dict(source=market['provenance'],input_sha256={k:hashlib.sha256(v).hexdigest() for k,v in raw.items()},
        adapter_sha256=hashlib.sha256(Path(__file__).with_name('market_execution_inputs.py').read_bytes()).hexdigest(),
        builder_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        documentation='https://tushare.pro/document/2?doc_id=214',historical_availability='unverified reconstruction')
    result['results_not_computed']=True
    a.output_dir.mkdir(parents=True,exist_ok=False)
    directory=a.output_dir/'inputs'
    directory.mkdir()
    for name,value in raw.items():
        (directory/(name+'.json')).write_bytes(value)
    def write(name,value):
        (a.output_dir/name).write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')
    write('market_snapshot.json',result)
    write('coverage.json',dict(status=result['status'],symbols=len(symbols),bars=len(result['bars']),
        reasons=dict(Counter(b['reason'] for b in result['bars'])),
        issues=result['issues'],production_writes=0,returns_computed=False))
    files=[*directory.glob('*.json'),a.output_dir/'market_snapshot.json',a.output_dir/'coverage.json']
    write('checksums.json',{str(f.relative_to(a.output_dir)):hashlib.sha256(f.read_bytes()).hexdigest() for f in files})
    print('EXECUTION_MARKET',len(symbols),'symbols',len(result['bars']),'bars',len(result['issues']),'issues',flush=True)


if __name__=='__main__':
    main()

"""Run the real public-datasheet and EDA tools against a credential-free fixture."""
import json
import time
from pathlib import Path

from eg_rag.design.chat import DesignArtifacts
from eg_rag.tools.knowledge import Knowledge
from eg_rag.tools import execute_tool


def main():
    folder=Path('artifacts/topology-validation').resolve()
    folder.mkdir(parents=True,exist_ok=True)
    (folder/'notes').mkdir(exist_ok=True)
    fixture=folder/'fixture.json'
    fixture.write_text(json.dumps({'vault':'notes','database':'knowledge.sqlite3'}))
    kb=Knowledge(fixture)
    cases={'amplifier':dict(supply_v=3.3,gain=2,input_min_v=.2,input_max_v=1),
           'ldo':dict(supply_v=5,output_v=3.3,load_ma=50),
           'i2c_temperature':dict(supply_v=3.3,speed_khz=400,bus_pf=100)}
    rows=[]
    for family,conditions in cases.items():
        start=time.monotonic()
        result=execute_tool(kb,'build_topology_project',dict(family=family,**conditions))
        pcb=result['pcb']
        assert result['status']=='verified' and result['checks']['netlist_passed']
        assert result['checks']['erc_exit_code']==pcb['drc_exit_code']==0 and pcb['pad_netlist_passed']
        bundle,_=DesignArtifacts(kb).file(result['design_id'],'bundle')
        row=dict(family=family,seconds=round(time.monotonic()-start,2),tool_only_model_tokens=0,
                 erc=len(result['checks']['erc_violations']),drc=pcb['drc_errors']+pcb['drc_warnings'],
                 unconnected=pcb['unconnected_count'],source=result['evidence'][0]['id'],bundle=str(bundle))
        rows.append(row)
        print(json.dumps(row),flush=True)
    (folder/'verified.json').write_text(json.dumps(rows,indent=2))

if __name__=='__main__':
    main()

"""Offline counterexamples for multi-source admission and voltage-qualified rows."""
from copy import deepcopy
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from checks.circuit_ir_flow import graph, TEXT
from eg_rag.agent import run_query
from eg_rag.design import admission
from eg_rag.design.circuit_ir import DEVICES, compile_spec
from eg_rag.design.ir_checks import audit
from eg_rag.integrations import lcsc, pro
from eg_rag.tools.electrical_limits import Limits
from eg_rag.tools.knowledge import Knowledge
from eg_rag.tools.registry import tools_for_turn

PART='XYZ9981AIDBVR'
CODE='C7777777'
PINS=[['1','OUT'],['2','V-'],['3','IN+'],['4','IN-'],['5','V+']]
GEOM=dict(mpn=PART,code=CODE,manufacturer='TI(德州仪器)',package='SOT-23-5',
          pads=[['1',51,-37.4],['2',51,0],['3',51,37.4],['4',-51,37.4],['5',-51,-37.4]],
          pins=PINS,symbol='s',footprint='f')
ENTRY=dict(part=PART,aliases=['XYZ9981',CODE],role='amplify',source='https://www.ti.com/lit/ds/symlink/xyz9981.pdf',
           symbol='Amplifier_Operational:XYZ9981xxDBV',footprint=admission.FP,
           pinmap=[[admission.AMP[label],label,admission.SIDES[admission.AMP[label]]] for _,label in PINS],
           native={key:GEOM[key] for key in ('mpn','code','package','symbol','footprint')},
           offer={'stock':8},supply=[1.8,5.5])
APPROVED={PART:ENTRY}


def circuit():
    ir=graph()
    for p in ir['parts'][1:3]:
        p['value']=PART
        p['pins'][1],p['pins'][4]=p['pins'][4],p['pins'][1]
    return ir


def chunk(page,text,line=1):
    return dict(id=f'{page}-{line}',page=page,line=line,document_hash='rev1',text=text)


def manual():
    return [chunk(3,'Pin Functions: XYZ9981\nPIN\n NAME SOIC SOT SC70\n +IN 3 3 1 I\n –IN 2'),
            chunk(3,'4 3 I\n OUT 6 1 4 O\n V+ 7 5 5\n V– 4 2 2',9),
            chunk(5,'Recommended Operating Conditions\n MIN MAX UNIT\nSupply voltage, VS 1.8 5.5 V'),
            chunk(30,PART+' Active Production SOT-23 (DBV) | 5')]


class AdmissionFlow(unittest.TestCase):
    def test_pin_table_across_chunks_and_conditions(self):
        e=admission.opamp_manual(deepcopy(ENTRY),manual())
        self.assertEqual(e['supply'],[1.8,5.5])
        self.assertEqual(e['pins']['functions']['4'],'-IN')
        self.assertEqual(e['pins']['continuation'],'3-9')
        for index,old,new in [(0,'SOT','DIP'),(1,'4 3 I','3 4 I'),(2,'Recommended Operating Conditions','Absolute Maximum Ratings'),
                              (3,PART,PART+'T'),(3,'DBV','DCK')]:
            rows=manual()
            rows[index]['text']=rows[index]['text'].replace(old,new)
            with self.subTest(old=old),self.assertRaises(ValueError):
                admission.opamp_manual(deepcopy(ENTRY),rows)
        rows=manual()
        rows[1]['page']=4
        with self.assertRaises(ValueError):
            admission.opamp_manual(deepcopy(ENTRY),rows)

    def test_pad_shape_identity_and_roles(self):
        self.assertEqual(admission.native_pins(GEOM),['out','gnd','plus','minus','vdd'])
        rotated=dict(GEOM,pads=[[n,y+100,10-x] for n,x,y in GEOM['pads']])
        self.assertEqual(admission.native_pins(rotated),admission.native_pins(GEOM))
        for bad in [dict(pads=GEOM['pads'][:-1]),dict(pads=[[n,-x,y] for n,x,y in GEOM['pads']]),
                    dict(manufacturer='unknown'),dict(pins=PINS[:-1]+[['5','OUT']]),
                    dict(package='SC70'),dict(code='invalid')]:
            with self.assertRaises(ValueError):
                admission.native_pins({**GEOM,**bad})

    def test_bad_offer_never_enters_the_tool_schema(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(pro,'search_devices',return_value=[GEOM]), \
             patch.object(admission,'qualify',return_value=deepcopy(ENTRY)), \
             patch.object(lcsc,'lookup',side_effect=OSError('shop unavailable')), \
             patch.object(lcsc,'item_page',return_value='123'), \
             patch.object(lcsc,'public_item') as item:
            offer=dict(code=CODE,mpn=PART,stock=3,minimum=1,maximum=-1,package='SOT-23-5',
                       tiers=[],reference_price=1,checked=datetime.now(timezone.utc).isoformat())
            for bad in [dict(code='C99999'),dict(stock=0),dict(package='SOT-23-6'),dict(brand='other')]:
                store=SimpleNamespace(knowledge=SimpleNamespace(config_directory=Path(tmp)/next(iter(bad))))
                item.return_value=[{**offer,**bad}]
                accepted,errors=admission.discover(store,PART)
                self.assertEqual(accepted,{})
                self.assertTrue(errors)

    def test_revision_change_blocks_build(self):
        rows=manual()
        entry=admission.opamp_manual(deepcopy(ENTRY),rows)
        lookup={h['id']:dict(h,source_url=entry['source']) for h in rows}
        store=SimpleNamespace(knowledge=SimpleNamespace(read=lookup.__getitem__))
        doc,proof,hits=admission.bind_manual(store,entry)
        self.assertEqual(doc.recommended,[1.8,5.5])
        self.assertIn(proof['continuation'],hits)
        lookup[proof['continuation']]['document_hash']='newer'
        with self.assertRaisesRegex(ValueError,'手册已更新'):
            admission.bind_manual(store,entry)

    def test_retry_only_transient_shop_failure(self):
        offer=dict(code=CODE,mpn=PART,stock=3,minimum=1,maximum=-1,package='SOT-23-5',
                   tiers=[],reference_price=1,checked=datetime.now(timezone.utc).isoformat())
        for first,calls in [(TimeoutError(),2),([],1),(ValueError('wrong identity'),1)]:
            with tempfile.TemporaryDirectory() as tmp, \
                 patch.object(lcsc,'lookup',side_effect=OSError()), \
                 patch.object(lcsc,'item_page',return_value='123'), \
                 patch.object(lcsc.time,'sleep'), \
                 patch.object(lcsc,'public_item',side_effect=[first,[offer]]) as item:
                quotes=lcsc.catalog_quotes({'items':[dict(part=PART)]},[],'',tmp,bindings={PART:ENTRY['native']})
                self.assertEqual(item.call_count,calls)
                self.assertEqual(PART in quotes['parts'],calls==2)

    def test_ir_is_turn_local(self):
        def enum(added):
            schema,=tools_for_turn(dict(_pro_planning=True,_admitted=added))
            return schema['function']['parameters']['properties']['intent']['properties']['parts']['items']['properties']['value']['enum']
        self.assertIn(PART,enum(APPROVED))
        self.assertNotIn(PART,enum({}))
        self.assertNotIn(PART,DEVICES)
        self.assertNotIn(PART,pro.LIB)
        with self.assertRaises(ValueError):
            compile_spec(circuit())
        with self.assertRaisesRegex(ValueError,'零漂'):
            audit(circuit(),TEXT+'零漂',approved=APPROVED)
        audit(circuit(),TEXT+'零漂',approved={PART:dict(ENTRY,sources={'zero_drift':{'page':1}})})
        spec=compile_spec(circuit(),approved=APPROVED)
        pins=next(p for p in pro.payload(spec)['parts'] if p['ref']=='U1')
        self.assertEqual((pins['code'],pins['nets']['2'],pins['nets']['5']),(CODE,'GND','P'))
        audit(circuit(),TEXT+PART+ ' '+CODE,approved=APPROVED)
        for bad in (TEXT+'C7777778',TEXT+'XY8888',TEXT+' '+PART+'T'):
            with self.assertRaises(ValueError):
                audit(circuit(),bad,approved=APPROVED)
        broken=circuit()
        broken['parts'][1]['pins']=graph()['parts'][1]['pins']
        with self.assertRaises(ValueError):
            audit(broken,TEXT,approved=APPROVED)
        with self.assertRaises(ValueError):
            audit(circuit(),TEXT,approved={PART:dict(ENTRY,supply=[4,5])})

    def test_quiet_static_path_and_condition_based_discovery(self):
        with patch.object(admission.catalog,'scan',return_value=[dict(key='FAKE25DBV',description='Fixed Output 2.5V')]):
            self.assertEqual(admission.targets('稳压到 2.5 V，供电 5 V'),['FAKE25DBVR'])
            self.assertEqual(admission.targets('稳压到 3.3 V，输入 0.2 至 2.5 V'),[])
        self.assertEqual(admission.targets(TEXT),[])
        self.assertEqual(admission.targets('指定 '+CODE),[CODE])
        self.assertEqual(admission.targets('请用'+PART+'跟随'),[PART])

    def test_request_discovery_to_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'fixture.json'
            (path.parent/'vault').mkdir()
            path.write_text(json.dumps(dict(vault='vault',database='runtime/index.db',provider='deepseek')),encoding='utf8')
            kb=Knowledge(path)
            kb.index()
            def chat(messages,config,**kwargs):
                self.assertIn(PART,messages[0]['content'])
                self.assertIn(PART,config['_admitted'])
                return {'tool_calls':[dict(id='new',type='function',function=dict(
                    name='build_topology_project',arguments=json.dumps(dict(family='multi',intent=circuit()))))]}
            with patch('eg_rag.design.admission.discover',return_value=(APPROVED,[])) as discover, \
                 patch('eg_rag.design.ir_build.build',side_effect=ValueError('商城无报价')) as build:
                run_query(kb,TEXT+PART,chat=chat,session_id='a')
            discover.assert_called_once()
            self.assertEqual(build.call_args.args[-1],APPROVED)

    def test_ratio_bound_does_not_cross_pins_or_revisions(self):
        head=chunk(5,'V+ > 2 V, IOL = 3 mA 0 0.4\n SDA\n V+ < 2 V, IOL = 3 mA 0 0')
        tail=chunk(5,'.2 × (V+)\n VOL Output logic V\n ALERT\n V+ < 2 V, IOL = 3 mA 0 0.1 × (V+)',30)
        anchor=dict(chunk(5,'',10),spec=dict(section='Electrical Characteristics',parameter='V OL Output logic SDA',
                    unit='V',conditions='V+ > 2 V, IOL = 3 mA',limits={'max':.4}))
        d=Limits([head,anchor,tail],'U1')
        self.assertEqual(d.low_output(1.8),(.36,3))
        self.assertEqual(d.low_output(3.3),(.4,3))
        self.assertIsNone(d.low_output(2))
        for bad in [dict(tail,document_hash='rev2'),dict(tail,page=6),dict(tail,text='.2 × (VDD)\n VOL Output logic V')]:
            self.assertIsNone(Limits([head,anchor,bad],'U1').low_output(1.8))

    def test_release_only_idle_cache_under_pressure(self):
        from eg_rag.tools import retrieval
        with patch.object(retrieval,'encoder') as encoder,patch.object(retrieval,'reranker') as ranker:
            encoder.cache_info.return_value.currsize=1
            with patch.object(retrieval,'_available_commit',side_effect=[None,4*1024**3,1024**3]):
                self.assertFalse(retrieval.release_for_cad())
                self.assertFalse(retrieval.release_for_cad())
                self.assertTrue(retrieval.release_for_cad())
            encoder.cache_clear.assert_called_once()
            ranker.cache_clear.assert_called_once()

    def test_native_creation_and_drawing_have_separate_budgets(self):
        from contextlib import nullcontext
        with patch.object(pro,'payload',return_value={}), \
             patch.object(pro,'window',side_effect=lambda *args:nullcontext('mock')), \
             patch.object(pro,'project_file',return_value='example.eprj3'), \
             patch.object(pro,'cli',side_effect=[dict(name='mock',uid='mock'),dict(drc=True)]) as cli:
            self.assertEqual(pro.generate({}),dict(drc=True))
            self.assertEqual(len(cli.call_args_list),2)
            for invocation in cli.call_args_list:
                args=invocation.args
                budget=int(args[args.index('--timeout')+1])
                self.assertTrue(60000<budget<210000)

    def test_public_identity_and_price(self):
        record=dict(productModel=PART,productId=777,productCode=CODE,isShowPrice=True,
                    hasStockNow='yes',productStockStatus='yes',validStockNumber=3,stockNumber=8,
                    encapsulationModel='SOT-23-5',minBuyNumber=1)
        def page(age):
            data=dict(webData=dict(productRecord=record,brandVO=dict(brandName='TI(德州仪器)')),price=1.25,
                      pageGeneratedAt=(datetime.now(timezone.utc)-timedelta(hours=age)).isoformat())
            return '<script id="__NEXT_DATA__">'+json.dumps(dict(props=dict(pageProps=data)))+'</script>'
        quotes=lcsc.detail(page(0),PART,'777')
        self.assertEqual(quotes[0]['tiers'],[])
        self.assertEqual(lcsc.order(PART,2,'SOT-23-5',CODE,offers=quotes)['total'],2.5)
        self.assertFalse(lcsc.detail(page(0),PART+'T','777'))
        with self.assertRaises(ValueError):
            lcsc.detail(page(2),PART,'777')
        for code,qty in [(CODE,4),('C12345',1)]:
            with self.assertRaises(ValueError):
                lcsc.order(PART,qty,'SOT-23-5',code,offers=quotes)
        with patch.object(lcsc,'urlopen') as fetch:
            fetch.return_value.__enter__.return_value.url='https://easyeda.com/api/products/'+CODE+'/components?version=6.5.22'
            fetch.return_value.__enter__.return_value.read.return_value=b'{"result":{"lcsc":{"number":"C12345","id":777}}}'
            with self.assertRaises(ValueError):
                lcsc.item_page(CODE)

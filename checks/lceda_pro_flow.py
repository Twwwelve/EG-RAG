"""Offline checks: never contact the store or start a CAD client."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from datetime import datetime

from checks.catalog_flow import BASE, fixture
from eg_rag.design.board_planner import select
from eg_rag.integrations import lcsc, pro


class ProFlow(unittest.TestCase):
    def test_storefront_and_tiers(self):
        row=dict(productModel='ABC',productCode='C123',productId=12,isShowPrice=True,hasStockNow='yes',
                 productStockStatus='yes',validStockNumber=21,stockNumber=100,minBuyNumber=2,maxBuyNumber=20,
                 encapsulationModel='VSSOP-10-0.5mm',productPriceList=[
                    dict(startPurchasedNumber=1,endPurchasedNumber=9,productPrice='3.4'),
                    dict(startPurchasedNumber=10,endPurchasedNumber=-1,productPrice='2.8')])
        records=[dict(productVO=row),dict(productVO=row,isGuidePrice=True),
                 dict(productVO=dict(row,productModel='ABC1')),dict(productVO=dict(row,hasStockNow='no'))]
        data=dict(props=dict(pageProps=dict(soData=dict(searchResult=dict(productRecordList=records)))))
        offers=lcsc.parse('<script id="__NEXT_DATA__">'+json.dumps(data)+'</script>','ABC')
        self.assertEqual(len(offers),1)
        # Fresh quotes must compare exactly with the persisted project receipt.
        self.assertEqual(offers,json.loads(json.dumps(offers)))
        self.assertEqual(lcsc.order('ABC',1,offers=offers)['total'],6.8)
        self.assertEqual(lcsc.order('ABC',10,'VSSOP-10','C123',offers=offers)['total'],28)
        for args in [(21,), (2,'SOT-23'), (2,'','C456')]:
            with self.assertRaises(ValueError):
                lcsc.order('ABC',*args,offers=offers)
        with self.assertRaises(ValueError):
            lcsc.parse('<html>unavailable</html>','ABC')

    def test_snapshot_requires_consent(self):
        with TemporaryDirectory() as tmp, patch.object(lcsc,'lookup',side_effect=ValueError):
            item=pro.LIB['MCP6001R']
            path=Path(tmp)/'runtime/lcsc'
            path.mkdir(parents=True)
            offers=[dict(item,checked=datetime.now().date().isoformat(),snapshot=True,stock=2,
                         minimum=1,maximum=9,tiers=[[1,9,2.5]])]
            (path/(item['code']+'.json')).write_text(json.dumps(offers),encoding='utf8')
            def price(text):
                return lcsc.catalog_quotes({'items':[]},['amplify'],text,tmp)['parts']
            self.assertFalse(price(''))
            self.assertFalse(price('不允许当日快照'))
            with self.assertRaises(ValueError):
                price('采购数量 1.5')
            self.assertFalse(price('允许当日快照，采购数量 3'))
            self.assertTrue(price('允许当日快照')['MCP6001R']['snapshot'])

    def test_missing_fixed_part_blocks_even_when_adc_available(self):
        data=fixture()
        data['quotes']=dict(currency='CNY',excluded=[],parts={'AZ9016':{'total':3},'RX9033':{'total':1}})
        with self.assertRaisesRegex(ValueError,'库存'):
            select(BASE,data)
        data['quotes']['parts']['TMP102AIDRLR']={'total':4}
        report={}
        select(BASE+'成本优先',data,report)
        self.assertEqual(report['candidates'][0]['cost_cny'],8)
        self.assertIsNone(report['candidates'][0]['cost_usd'])

    def test_native_drc_and_routing_are_required(self):
        spec={'components':[{'pins':{'1':'out'}}]}
        good=dict(schPins=1,pcbPins=1,parts=1,name='example',tracks=2,route='completed',drc=True,
                  schDrc=True,issues=[],details=dict(state='passed',failedItems=0,totalCount=0,violations=[]))
        pro.verify(good,spec)
        for change in [dict(pcbPins=0),dict(route='timeout'),dict(tracks=0),dict(drc=False),
                       dict(issues=[{'type':'error'}]),dict(details=dict(good['details'],failedItems=1))]:
            with self.assertRaises(ValueError):
                pro.verify(dict(good,**change),spec)

    def test_standard_edition_stays_independent(self):
        self.assertFalse(lcsc.requested('生成嘉立创原理图'))
        self.assertTrue(lcsc.requested('生成嘉立创 EDA 专业版 PCB'))

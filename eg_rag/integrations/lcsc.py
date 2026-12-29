"""Public LCSC China catalogue. No accounts, checkout, uploads or quote substitution."""
from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache
import json
import math
from pathlib import Path
import re
import time
from urllib.parse import quote
from urllib.request import urlopen, Request

SEARCH = 'https://so.szlcsc.com/global.html?k='


def parse(html, model):
    block = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>',html,re.S)
    if not block:
        raise ValueError('商城无可读的公开库存与阶梯价')
    records=json.loads(block[1])['props']['pageProps']['soData']['searchResult']['productRecordList']
    offers=[]
    for rec in records:
        p=rec['productVO']
        if p.get('productModel','').upper()!=model.upper():
            continue
        if not re.fullmatch('C[0-9]+',p.get('productCode','')) or not str(p.get('productId','')).isdigit():
            continue
        if (p.get('isShowPrice') is not True or p.get('hasStockNow')!='yes'
                or p.get('productStockStatus')!='yes' or rec.get('isGuidePrice')):
            continue
        tiers=[[int(t['startPurchasedNumber']),int(t['endPurchasedNumber']),float(t['productPrice'])]
               for t in p['productPriceList'] if t.get('productPrice')]
        offers.append(dict(mpn=p['productModel'],code=p['productCode'],package=p['encapsulationModel'],
                    stock=min(int(p['validStockNumber']),int(p['stockNumber'])),minimum=int(p['minBuyNumber']),
                    maximum=int(p['maxBuyNumber'] or -1),tiers=tiers,
                    url='https://item.szlcsc.com/'+str(p['productId'])+'.html'))
    return offers


@lru_cache(maxsize=100)
def _lookup(model,window):
    if not re.fullmatch(r'[a-zA-Z0-9()/.+_-]{1,70}',model):
        raise ValueError('无效订货号')
    with urlopen(Request(SEARCH+quote(model,safe=''),headers={'Accept-Language':'zh-CN'}),timeout=12) as r:
        if not r.url.startswith('https://so.szlcsc.com/'):
            raise ValueError('商城跳转异常')
        offers=parse(r.read(5000000).decode('utf8'),model)
    return [dict(o,checked=datetime.now(timezone.utc).isoformat(timespec='seconds')) for o in offers]


@lru_cache(maxsize=256)
def item_page(code):
    """Public CAD product metadata is an ID locator only. Never quote from this response."""
    if not re.fullmatch(r'C\d{1,12}',code):
        raise ValueError('无效商城编号')
    url='https://easyeda.com/api/products/'+code+'/components?version=6.5.22'
    with urlopen(Request(url,headers={'User-Agent':'EG-Agent/1.0'}),timeout=12) as r:
        if r.url!=url:
            raise ValueError('器件页跳转异常')
        product=json.loads(r.read(4000000))['result']['lcsc']
    if product['number']!=code or not re.fullmatch(r'\d{1,12}',str(product['id'])):
        raise ValueError('商城 C 编号与商品 ID 冲突')
    return str(product['id'])


def detail(html,model,page):
    """Product page price is indicative only, not a verified quantity bracket."""
    block=re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>',html,re.S)
    if not block:
        raise ValueError('未取得商品详情')
    props=json.loads(block[1])['props']['pageProps']
    data=props['webData']
    p=data['productRecord']
    if (str(p['productId'])!=page or p['productModel'].upper()!=model.upper()
            or not re.fullmatch('C[0-9]+',p['productCode']) or p.get('isShowPrice') is not True
            or p.get('hasStockNow')!='yes' or p.get('productStockStatus')!='yes'):
        return []
    unit=float(props['price'])
    checked=datetime.fromisoformat(props['pageGeneratedAt'].replace('Z','+00:00'))
    if not math.isfinite(unit) or unit<=0 or checked.tzinfo is None or not (
            -120<=(datetime.now(timezone.utc)-checked).total_seconds()<3600):
        raise ValueError('商品页缺少有效的近期参考价')
    return [dict(mpn=p['productModel'],code=p['productCode'],package=p['encapsulationModel'],
                 brand=data['brandVO']['brandName'],stock=min(int(p['validStockNumber']),int(p['stockNumber'])),
                 minimum=int(p['minBuyNumber']),maximum=int(data.get('limitNumberPrice') or -1),
                 reference_price=unit,tiers=[],checked=checked.isoformat(timespec='seconds'),
                 url='https://item.szlcsc.com/'+page+'.html')]


@lru_cache(maxsize=100)
def public_item(model,page,window):
    if not re.fullmatch(r'[0-9]{1,12}',page):
        raise ValueError('商品编号无效')
    url='https://item.szlcsc.com/'+page+'.html'
    with urlopen(Request(url,headers={'Accept-Language':'zh-CN'}),timeout=12) as r:
        if r.url!=url:
            raise ValueError('未取得立创商城商品详情')
        return detail(r.read(3000000).decode('utf8'),model,page)


def lookup(model):
    return _lookup(model,int(time.time()//300))


def order(model,qty,package='',expected_code=None,*,offers=None):
    if type(qty) is not int or qty<1:
        raise ValueError('无效采购数量')
    valid=[]
    for o in lookup(model) if offers is None else offers:
        if o['mpn'].upper()!=model.upper():
            continue
        if expected_code and o['code']!=expected_code:
            continue
        if package and not re.fullmatch(re.escape(package)+r'(?:-0\.5mm)?',o['package'],re.I):
            continue
        buy=max(qty,o['minimum'])
        if buy>o['stock'] or 0<o['maximum']<buy:
            continue
        price=[p for a,b,p in o['tiers'] if 0<a<=buy and (b==-1 or buy<=b) and 0<p<1e8]
        if not price and o.get('reference_price'):
            price=[o['reference_price']]
        if len(price)!=1:
            continue
        valid.append(dict(o,required=qty,buy=buy,unit=price[0],total=float(Decimal(str(price[0]))*buy)))
    if not valid:
        raise ValueError(model+' 无满足数量和封装要求的在售报价')
    return min(valid,key=lambda o:o['total'])


def requested(text):
    if re.search(r'标准版|(?:不要|不用|无需|禁止)\s*(?:用)?嘉立创',text):
        return False
    if ('嘉立创' in text and not re.search('打样|下单|贴片|代工|商城|KiCad|嘉立创原理图',text,re.I)
            and re.search('电路板|PCB|布线|工程',text,re.I)):
        return True
    return bool(re.search(r'(?:嘉?立创\s*(?:EDA\s*)?(?:专业版|Pro)|(?:J?LCEDA|EasyEDA)[\s-]*Pro|嘉立创\s*EDA(?!\s*标准版))',text,re.I))


def catalog_quotes(catalog,roles,text,directory,*,counts=None,bindings=None):
    from .pro import LIB
    from ..design.device_library import MODULES
    numbers=re.findall(r'(?:采购数量|板数|采购)\s*[：:]?\s*([+-]?\d+(?:\.\d+)?)',text)
    if any(not n.isdigit() for n in numbers):
        raise ValueError('采购数量需要为正整数')
    consent=bool(re.search(r'(?:^|[。；，,\s])允许当日快照(?=[。；，,\s]|$)',text))
    qty=int(numbers[0]) if numbers else 1
    if len(numbers)>1 or not 1<=qty<=100000:
        raise ValueError('请指定唯一采购数量（1 至 100000 套）')
    keys={item['part'] for item in catalog['items']}
    keys.update(c.part for role in roles if role not in ('sample','regulate') for c in MODULES[role])
    parts={}
    failed=[]
    cache=Path(directory)/'runtime/lcsc'
    cache.mkdir(exist_ok=True,parents=True)
    blocked=False
    for key in sorted(keys):
        part=LIB.get(key) or (bindings or {}).get(key)
        if not part:
            failed.append(key)
            continue
        file=cache/(part['code']+'.json')
        offers=None
        fallback=None
        if file.is_file():
            data=json.loads(file.read_text('utf8'))
            if bindings is None and any(o.get('reference_price') for o in data):
                data=[]  # legacy optimizers require real tiers
            if consent and data and all(
                    datetime.fromisoformat(o['checked']).astimezone().date()==datetime.now().date()
                    for o in data):
                fallback=[dict(o,snapshot=True) for o in data]
            if data and all(not o.get("snapshot") and 0<=(datetime.now(timezone.utc)-datetime.fromisoformat(o['checked'])).total_seconds()<300 for o in data):
                offers=data
        if offers is None and not blocked:
            try:
                offers=lookup(part['mpn'])
                file.write_text(json.dumps(offers),encoding='utf8')
            except (OSError,KeyError,TypeError,ValueError):
                blocked=True
        if offers is None and bindings is not None:
            for attempt in range(2):
                try:
                    page=item_page(part['code'])
                    offers=public_item(part['mpn'],page,int(time.time()//300))
                except OSError as exc:
                    if attempt or getattr(exc,'code',None) in (400,401,403,404,429):
                        break
                    time.sleep(.5)
                    continue
                except (KeyError,TypeError,ValueError):
                    break
                if offers:
                    file.write_text(json.dumps(offers),encoding='utf8')
                break  # never retry or substitute a snapshot for an explicit stock rejection
        if offers is None:
            offers=fallback
        if offers is None:
            failed.append(key)
            continue
        try:
            parts[key]=order(part['mpn'],qty*(counts[key] if counts else 1),part['package'],part['code'],offers=offers)
        except ValueError:
            failed.append(key)
    return dict(currency='CNY',quantity=qty,parts=parts,excluded=failed)

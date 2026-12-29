// Public system library only. User text never enters executable code.
const groups = await eda.lib_Device.batchSearchDevices({
  uid:"lcsc", queries:__CLI__.args.queries.map(wd=>({wd,limit:8}))
});
const candidates=new Map();
for(const g of groups) for(const dev of [...g.devices].sort((a,b)=>
  Number(String(a.attributes?.['Manufacturer Part']).endsWith('T'))-
  Number(String(b.attributes?.['Manufacturer Part']).endsWith('T')))){
  if(!dev.attributes)continue;
  const a=dev.attributes, mpn=a['Manufacturer Part'], code=a['Supplier Part'];
  if(!/^TI(?:\(|$)/.test(a.Manufacturer) || !/^[A-Z0-9]+DBV[RT]$/.test(mpn) ||
     a['Supplier Footprint']!=='SOT-23-5' || !/^C\d+$/.test(code) ||
     !dev.symbol?.uuid || !dev.footprint?.uuid)continue;
  if(!mpn.startsWith(g.wd.toUpperCase()) && code!==g.wd)continue;
  candidates.set(code,{mpn,code,package:a['Supplier Footprint'],manufacturer:a.Manufacturer,
    symbol:dev.symbol.uuid,footprint:dev.footprint.uuid,land:dev.footprint.title,
    output:a['Output Voltage']||'',supply:a['Single Supply']||''});
  break;
}
if(!candidates.size)return [];
const matches=await eda.lib_Device.getByLcscIds([...candidates.keys()]);
const result=[];
for(const d of matches){
  const c=candidates.get(d.otherProperty['Supplier Part']);
  if(!c || c.mpn!==d.otherProperty['Manufacturer Part'] ||
     c.symbol!==d.symbolUuid || c.footprint!==d.footprintUuid)continue;
  const s=await eda.lib_Symbol.getGeometry(c.symbol,d.libraryUuid);
  const f=await eda.lib_Footprint.getGeometry(c.footprint,d.libraryUuid);
  if(!s?.pins || !f?.pads)continue;
  result.push({...c,pins:s.pins.map(p=>[p.pinNumber,p.pinName]),
    pads:f.pads.map(p=>[p.padNumber,p.x,p.y])});
}
return result;

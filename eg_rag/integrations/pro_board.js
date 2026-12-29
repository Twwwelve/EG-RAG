// Official Pro CLI invoke body. Data is passed separately as JSON.
const input = __CLI__.args;
if (!await eda.sys_Environment.isHalfOfflineMode()) throw Error('需要半离线模式，未创建云端工程');
const codes = [...new Set(input.parts.map(p=>p.code))];
const devices = await eda.lib_Device.getByLcscIds(codes);
const byCode = new Map(devices.map(d=>[d.otherProperty['Supplier Part'],d]));
for(const part of input.parts){
  const device=byCode.get(part.code);
  if(!device?.footprintUuid || !device.symbolUuid ||
     (part.symbol && (part.symbol!==device.symbolUuid || part.footprint!==device.footprintUuid)) ||
     device.otherProperty['Manufacturer Part']?.toUpperCase()!==part.mpn.toUpperCase())
    throw Error('专业版器件、封装或订货号不一致 '+part.code);
}
const {name,uid}=input;
let info;
for(let i=0;i<50;i++){
  await new Promise(resolve=>eda.sys_Timer.setTimeoutTimer('tree-'+i,500,resolve));
  info=await eda.dmt_Project.getCurrentProjectInfo();
  if(info?.uuid===uid && info.data.some(d=>d.pcb && d.schematic?.page?.length))break;
}
if(info?.uuid!==uid)throw Error("工程切换失败");
const board=info.data.find(d=>d.pcb && d.schematic?.page?.length);
if(!board)throw Error('新工程缺少默认电路板');
const ctx={projectId:uid,schematicName:board.schematic.name,pageName:board.schematic.page[0].name};
function must(res,stage){
  if(!res?.ok) throw Error(stage+' '+JSON.stringify(res?.error));
  return res.value;
}
async function openDoc(id){
  const tab=await eda.dmt_EditorControl.openDocument(id);
  await eda.dmt_EditorControl.waitForDocumentReady(tab);
}
await new Promise(resolve=>eda.sys_Timer.setTimeoutTimer('schema',2200,resolve));
input.parts.sort((a,b)=>Object.keys(a.nets).length-Object.keys(b.nets).length);
const delta={left:[-35,0],right:[35,0],top:[0,35],bottom:[0,-35],up:[0,35],down:[0,-35]};
for(const part of input.parts){
  const device=byCode.get(part.code);
  const {primitiveId}=must(await eda.sch_SourcePrimitiveComponent.add({...ctx,
    libraryUuid:device.libraryUuid,name:device.name,x:part.x,y:part.y,
    designator:part.ref,rotation:0,mirror:false,properties:part.ref.startsWith("C")?{Name:part.value}:{}}),part.ref);
  const pins=must(await eda.sch_SourcePin.getGeometry({...ctx,primitiveId}),part.ref);
  if(pins.length!==Object.keys(part.nets).length)throw Error('引脚数不符 '+part.ref);
  for(const pin of pins){
    const net=part.nets[pin.pinNumber];
    if(net===undefined)throw Error('未知引脚 '+part.ref+pin.pinNumber);
    if(!net){
      must(await eda.sch_SourcePin.setNoConnect({...ctx,primitiveId,pinId:pin.pinId,noConnect:true}),'NC '+part.ref+'.'+pin.pinNumber);
      continue;
    }
    const {x,y}=pin;
    const [dx,dy]=delta[pin.side];
    must(await eda.sch_SourcePrimitiveWire.add({...ctx,line:[x,y,x+dx,y+dy],net}),net);
  }
}
must(await eda.sch_SourceDocument.waitForPersistReady({projectId:uid,timeoutMs:60000}),'持久化');
await openDoc(board.schematic.page[0].uuid);
await eda.sch_Document.waitForAllDocsConsistent();
await eda.sch_Document.save();
await new Promise(resolve=>eda.sys_Timer.setTimeoutTimer('settle',2000,resolve));
const readback={};
function validate(raw,stage){
  const pinMap={};
  const components=Object.values(JSON.parse(raw).components);
  if(components.length!==input.parts.length)throw Error(stage+' 元件数 '+components.length);
  let pins=0;
  for(const part of input.parts){
    const comp=components.find(c=>c.props.Designator===part.ref);
    if(!comp || comp.props['Supplier Part']!==part.code)throw Error(stage+' 料号 '+part.ref);
    for(const [num,net] of Object.entries(part.nets)){
      const pin=(comp.pinInfoMap||comp.pins||{})[num];
      if(!pin || (pin.net||'')!==net)throw Error(stage+' 网络 '+part.ref+'.'+num+' '+pin?.net+' expected '+net);
      pinMap[part.ref+'.'+num]=pin.net||'NC';
      pins++;
    }
  }
  readback[stage]=pinMap;
  return pins;
}
const schPins=validate(await eda.sch_Netlist.getNetlist(),'原理图');
const schDrc=await eda.sch_Drc.check(true,false,false);
const issues=await eda.sch_Drc.check(true,false,true);
await openDoc(board.pcb.uuid);
const w=50/0.0254,h=40/0.0254;
const poly=eda.pcb_MathPolygon.createPolygon([0,0,'L',w,0,w,-h,0,-h,0,0]);
if(!await eda.pcb_PrimitivePolyline.create('',11,poly,5,false))throw Error('板框创建失败');
await eda.pcb_Document.importChanges(undefined,true);
const components=await eda.pcb_PrimitiveComponent.getAll();
for(const part of input.parts){
  const comp=components.find(c=>c.getState_Designator()===part.ref);
  if(!comp) throw Error('PCB 缺少 '+part.ref);
  await eda.pcb_PrimitiveComponent.modify(comp.getState_PrimitiveId(),{x:part.bx,y:part.by,rotation:part.ref.startsWith('J')?270:0});
}
await eda.pcb_Document.save();
validate(await eda.pcb_Net.getNetlist(),'PCB');
let route='unavailable';
try {
  const {jobId}=await eda.pcb_Document.startAutoRouting({optimization:2});
  for(let i=0;i<45;i++){
    const s=await eda.pcb_Document.getAutoJobStatus(jobId);
    route=s.state;
    if(['completed','failed','canceled'].includes(route))break;
    await new Promise((resolve,reject)=>{
      if(!eda.sys_Timer.setTimeoutTimer('poll-'+jobId+'-'+i,1000,resolve))reject(Error('timer'));
    });
  }
  if(!['completed','failed','canceled'].includes(route)){
    await eda.pcb_Document.cancelAutoJob(jobId);route='timeout';
  }
} catch(e){route='unavailable: '+e.message.slice(0,100)}
await eda.pcb_Document.save();
const pcbPins=validate(await eda.pcb_Net.getNetlist(),'PCB');
const drc=await eda.pcb_Drc.check(true,false,false);
const details=await eda.pcb_Drc.checkDetailed();
const tracks=(await eda.pcb_PrimitiveLine.getAll()).length;
await eda.pcb_Document.zoomToBoardOutline();
return {readback,issues,details,name,uid,schPins,pcbPins,schDrc,drc,route,tracks,parts:input.parts.length,pcb:board.pcb.uuid};

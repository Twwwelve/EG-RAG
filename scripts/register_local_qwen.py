"""Register the local endpoint via existing settings; never print credentials."""
import argparse
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from eg_rag.configuration import Configuration


def register(path,port):
    settings=Configuration(path)
    raw=settings.read()
    identifier=next((key for key,value in raw.get('model_profiles',{}).items()
                     if value.get('name')=='本地 Qwen＋LoRA'),None)
    values={'api_base':f'http://127.0.0.1:{port}/v1','model':'eg-qwen-lora-v4',
            'provider':'local','supports_tools':'enabled','api_key':''}
    if identifier:values['profile_id']=identifier
    else:values['new_profile_name']='本地 Qwen＋LoRA'
    public=settings.save(values)
    return {'active_model_profile':public['active_model_profile'],'model':public['effective_model'],
            'profiles':public['model_profiles']}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,default=ROOT/'config.json')
    parser.add_argument('--port',type=int,default=8767)
    args=parser.parse_args()
    import json
    print(json.dumps(register(args.config,args.port),ensure_ascii=False))


if __name__=='__main__':main()

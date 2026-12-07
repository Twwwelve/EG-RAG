"""Register the local endpoint via existing settings; never print credentials."""
import argparse
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from eg_rag.configuration import Configuration
from eg_rag.integrations.local_qwen import MODEL_NAME


def retire_adapter(path, port):
    """Remove only this retired local service; keep the active choice and other profiles."""
    settings = Configuration(path)
    with settings.lock:
        raw = settings.read()
        profiles = raw.get('model_profiles', {})
        def obsolete(profile):
            return profile.get('provider') == 'local' and profile.get('model') == 'eg-qwen-lora-v4'
        retired = [key for key, profile in profiles.items() if obsolete(profile)]
        legacy = obsolete(raw)
        if not retired and not legacy:
            return {'removed_profiles': 0, 'migrated_legacy': False}
        base = next((key for key, profile in profiles.items()
                     if profile.get('provider') == 'local' and profile.get('model') == MODEL_NAME), None)
        if base is None:
            from uuid import uuid4
            base = uuid4().hex
            profiles[base] = {'name': '本地 Qwen 底座', 'provider': 'local', 'model': MODEL_NAME,
                              'api_base': f'http://127.0.0.1:{port}/v1', 'api_key': '', 'supports_tools': 'enabled'}
        for key in retired:
            del profiles[key]
        raw['model_profiles'] = profiles
        kinds = raw.setdefault('model_type_profiles', {})
        if kinds.get('local') in retired or 'local' not in kinds:
            kinds['local'] = base
        if raw.get('active_model_profile', 'default') in retired or not raw.get('active_model_profile') and legacy:
            raw['active_model_profile'] = base
        if legacy:
            active = profiles.get(raw.get('active_model_profile'), profiles[base])
            for key in ('provider','model','api_base','api_key','api_base_env','model_env','api_key_env',
                        'supports_tools','reasoning_effort','context_window_tokens','context_output_tokens'):
                raw.pop(key, None)
                if key in active:
                    raw[key] = active[key]
        settings._write(raw)
        return {'removed_profiles': len(retired), 'migrated_legacy': legacy}


def register(path,port):
    settings=Configuration(path)
    raw=settings.read()
    identifier=next((key for key,value in raw.get('model_profiles',{}).items()
                     if value.get('provider')=='local' and value.get('model')==MODEL_NAME),None)
    values={'api_base':f'http://127.0.0.1:{port}/v1','model':MODEL_NAME,
            'provider':'local','supports_tools':'enabled','api_key':''}
    if identifier:values['profile_id']=identifier
    else:values['new_profile_name']='本地 Qwen 底座'
    public=settings.save(values)
    return {'active_model_profile':public['active_model_profile'],'model':public['effective_model'],
            'profiles':public['model_profiles']}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,default=ROOT/'config.json')
    parser.add_argument('--port',type=int,default=8767)
    parser.add_argument('--retire-v4',action='store_true',help='迁移旧 V4 专用配置，保留当前其他模型的选择')
    args=parser.parse_args()
    import json
    print(json.dumps((retire_adapter if args.retire_v4 else register)(args.config,args.port),ensure_ascii=False))


if __name__=='__main__':main()

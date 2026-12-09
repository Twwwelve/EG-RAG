"""Atomic settings updates and secret-free views for the local interface."""

import json
import os
import threading
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = PROJECT_ROOT / "config.json"
KNOWLEDGE_PACK = PROJECT_ROOT / "knowledge-pack"
BUNDLED_SOURCE_MANIFEST = KNOWLEDGE_PACK / "cloud-sources.json"


def effective_model(config):
    profiles=config.get('model_profiles',{})
    selected=config.get('active_model_profile')
    if selected and selected in profiles:
        result=dict(config)
        for key in ('api_base','model','api_key','provider','api_base_env','api_key_env','model_env','reasoning_effort','supports_tools',
                    'context_window_tokens','context_output_tokens'):
            result.pop(key,None)
        result.update(profiles[selected])
        for key,suffix,legacy in [('api_base_env','BASE','EG_RAG_API_BASE'),('api_key_env','KEY','EG_RAG_API_KEY'),('model_env','MODEL','EG_RAG_MODEL')]:
            result.setdefault(key,legacy if selected=='default' else 'EG_PROFILE_'+selected+'_'+suffix)
        return result
    return dict(config)


class Configuration:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.lock = threading.Lock()

    def read(self):
        return json.loads(self.path.read_text(encoding="utf-8-sig"))

    def public(self):
        raw=self.read()
        config = effective_model(raw)
        base_env = config.get("api_base_env", "EG_RAG_API_BASE")
        key_env = config.get("api_key_env", "EG_RAG_API_KEY")
        model_env = config.get("model_env", "EG_RAG_MODEL")
        categories={}
        available=raw.get('model_profiles') or {'default':raw}
        for kind in ('local','other'):
            matches=[key for key,value in available.items() if ('local' if value.get('provider')=='local' else 'other')==kind]
            preferred=raw.get('model_type_profiles',{}).get(kind)
            active=raw.get('active_model_profile','default')
            chosen=preferred if preferred in matches else active if active in matches else next(iter(matches),None)
            if chosen is None:categories[kind]=None;continue
            item=effective_model({**raw,'model_profiles':available,'active_model_profile':chosen})
            categories[kind]={'profile_id':chosen,'provider':item.get('provider','deepseek'),
                'api_base':item.get('api_base',''),'model':item.get('model',''),
                'has_api_key':bool(item.get('api_key') or os.environ.get(item.get('api_key_env','EG_RAG_API_KEY')))}
        return {"provider":config.get('provider','deepseek'),
                'model_categories':categories,
                'active_model_profile':raw.get('active_model_profile','default'),
                'model_profiles':[{'id':k,'name':v.get('name',k)} for k,v in raw.get('model_profiles',{'default':{'name':'当前模型'}}).items()],
                'supports_tools':config.get('supports_tools','enabled'),
                "api_base": config.get("api_base", ""), "model": config.get("model", ""),
                "thinking": "enabled",
                "reasoning_effort": config.get("reasoning_effort", "high"),
                "has_api_key": bool(os.environ.get(key_env) or config.get("api_key")),
                "key_source": "environment" if os.environ.get(key_env) else "config",
                "effective_base": os.environ.get(base_env) or config.get("api_base", ""),
                "effective_model": os.environ.get(model_env) or config.get("model", ""),
                "vault": config["vault"]}

    def save(self, values):
        if set(values) - {"api_base", "model", "api_key", "thinking", "reasoning_effort",'provider','profile_id','new_profile_name','supports_tools'}:
            raise ValueError("设置中包含不支持的字段。")
        if any(not isinstance(value, str) for value in values.values()):
            raise ValueError("设置字段必须为字符串。")
        with self.lock:
            raw=self.read()
            fields=('api_base','model','api_key','provider','api_base_env','api_key_env','model_env','reasoning_effort','supports_tools',
                    'context_window_tokens','context_output_tokens')
            profiles=raw.get('model_profiles') or {'default':{k:raw[k] for k in fields if k in raw}}
            profiles['default']=profiles.get('default',{})
            profiles['default'].setdefault('name','原有模型')
            for key,value in [('api_base_env','EG_RAG_API_BASE'),('api_key_env','EG_RAG_API_KEY'),('model_env','EG_RAG_MODEL')]:
                profiles['default'].setdefault(key,value)
            selected=values.get('profile_id',raw.get('active_model_profile','default'))
            if values.get('new_profile_name','').strip():
                selected=uuid4().hex
                profiles[selected]={'name':values['new_profile_name'].strip(), 'provider':'openai_compatible',
                    'api_base_env':'EG_PROFILE_'+selected+'_BASE','api_key_env':'EG_PROFILE_'+selected+'_KEY',
                    'model_env':'EG_PROFILE_'+selected+'_MODEL'}
            if selected not in profiles:raise ValueError('模型配置不存在。')
            config=dict(profiles[selected])
            if set(values)=={'profile_id'}:
                raw.update(model_profiles=profiles,active_model_profile=selected)
                kind='local' if config.get('provider')=='local' else 'other'
                raw.setdefault('model_type_profiles',{})[kind]=selected
                self._write(raw)
                return self.public()
            base = values.get("api_base", config.get("api_base", "")).strip().rstrip("/")
            url = urlsplit(base)
            if url.scheme not in {"https", "http"} or not url.hostname or url.username or url.password or url.query or url.fragment:
                raise ValueError("请填写有效的 API 基础地址。")
            if url.scheme == "http" and url.hostname not in {"localhost", "127.0.0.1", "::1"}:
                raise ValueError("远程模型服务需要使用 HTTPS 地址。")
            model = values.get("model", config.get("model", "")).strip()
            provider=values.get('provider',config.get('provider','deepseek'))
            if provider not in {'deepseek','openai_compatible','local'}:raise ValueError('不支持的模型服务类型。')
            supports=values.get('supports_tools',config.get('supports_tools','enabled'))
            if supports not in {'enabled','disabled'}:raise ValueError('工具能力设置无效。')
            effort = values.get("reasoning_effort", config.get("reasoning_effort", "high"))
            if not model:
                raise ValueError("请填写模型名称。")
            if effort not in {"low", "high", "max"}:
                raise ValueError("推理强度必须为 low、high 或 max。")
            config.update(api_base=base, model=model, thinking="enabled", reasoning_effort=effort)
            previous=urlsplit(profiles[selected].get('api_base',''))
            if (url.scheme,url.netloc)!=(previous.scheme,previous.netloc) or provider!=profiles[selected].get('provider','deepseek'):
                config['api_key']=''
                config.update(api_base_env='EG_PROFILE_'+selected+'_BASE',api_key_env='EG_PROFILE_'+selected+'_KEY',model_env='EG_PROFILE_'+selected+'_MODEL')
            config.update(provider=provider,supports_tools=supports)
            if values.get("api_key", "").strip():
                config["api_key"] = values["api_key"].strip()
            profiles[selected]=config
            raw.update(model_profiles=profiles,active_model_profile=selected)
            raw.setdefault('model_type_profiles',{})['local' if provider=='local' else 'other']=selected
            # Retain legacy top-level fields for existing launchers.
            raw.update({k:config[k] for k in fields if k in config})
            self._write(raw)
        return self.public()

    def _write(self, config):
        temporary=self.path.with_name(self.path.name+'.'+uuid4().hex+'.tmp')
        try:
            temporary.write_text(json.dumps(config,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
            os.replace(temporary,self.path)
        finally:temporary.unlink(missing_ok=True)

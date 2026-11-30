"""Bounded bridge to source-owned Feishu framework editing; no mirror data writes."""
import json
import time
from typing import Annotated
import httpx
from pydantic import Field, model_validator, field_validator
from . import frameworks,service

def language_label(value):
    return {'zh':'中文','zh-cn':'中文','zh-tw':'中文','th':'泰语','en':'英语','vi':'越南语','id':'印尼语'}.get(value.strip().lower(),value.strip())

class Segment(frameworks.Contract):
    key: frameworks.Identifier
    role: str = Field(min_length=1,max_length=200)
    original_language: str = Field(max_length=100)
    script_original: frameworks.ContentText
    script_zh: frameworks.ContentText
    script_th: frameworks.ContentText
    visual_description: frameworks.ContentText
    replacement_description: frameworks.ContentText
    material_description: str = Field(min_length=1,max_length=4000)
    edit_notes: frameworks.ContentText
    start: float | None = Field(ge=0,le=86400)
    end: float | None = Field(gt=0,le=86400)

    @field_validator('original_language')
    @classmethod
    def language_label(cls,value):
        return language_label(value)

class Document(frameworks.Contract):
    request_id: Annotated[str,Field(pattern=r'^[a-f0-9-]{36}$')]
    product_id: frameworks.Identifier
    framework_id: frameworks.Identifier | None
    expected_revision: frameworks.Revision | None
    name: str = Field(min_length=1,max_length=300)
    declared_version: str = Field(max_length=100)
    source_url: str = Field(max_length=2000)
    source_note: frameworks.ContentText
    segments: list[Segment] = Field(min_length=1,max_length=100)

    @model_validator(mode='after')
    def validate_segments(self):
        if bool(self.framework_id)!=bool(self.expected_revision):raise ValueError('框架和版本必须同时提供')
        if not self.name.strip() or len({s.key for s in self.segments})!=len(self.segments):raise ValueError('名称为空或分镜重复')
        end=0
        for s in self.segments:
            if not s.role.strip() or not s.material_description.strip():raise ValueError('请填写结构作用和画面要求')
            if s.start is None and s.end is None:continue
            if s.start is None or s.end is None or s.start<end or s.end<=s.start:raise ValueError('参考时间无效、重叠或未成对填写')
            end=s.end
        return self

def exchange(path,params=None,body=None,actor=None):
    from . import native_library
    if native_library.enabled():return native_library.exchange(path,params,body,actor)
    headers={'Origin':frameworks.SOURCE_URL}
    try:
        with frameworks._client() as client:
            token_response=client.get(frameworks.SOURCE_URL+'/api/integration/v1/editor/session',headers=headers)
            if token_response.status_code!=200:raise service.DomainError('框架编辑服务尚未就绪；输入已保留',503)
            if len(token_response.content)>4096 or token_response.headers.get('content-type','').split(';')[0]!='application/json':raise service.DomainError('框架编辑会话格式无效',502)
            session=token_response.json()
            if not isinstance(session.get('token'),str) or len(session['token'])!=64:raise service.DomainError('框架编辑会话无效',502)
            headers['X-Workbench-Token']=session['token']
            if actor:headers['X-Workbench-Actor']=actor
            encoded=json.dumps(body,ensure_ascii=False).encode() if body is not None else None
            if encoded is not None:
                if len(encoded)>524288:raise service.DomainError('本次内容超过512KB，请减少内容',413)
                headers['Content-Type']='application/json'
            with client.stream('POST' if body is not None else 'GET',frameworks.SOURCE_URL+'/api/integration/v1/editor'+path,params=params,content=encoded,headers=headers) as response:
                data=bytearray();started=time.monotonic()
                for chunk in response.iter_bytes(16384):
                    data.extend(chunk)
                    if len(data)>1024*1024 or time.monotonic()-started>5:raise service.DomainError('框架编辑响应过大或超时',502)
                result=json.loads(data)
                if response.status_code not in {200,202}:
                    error=result.get('error')
                    raise service.DomainError(error[:500] if isinstance(error,str) else '框架保存未确认，请保留输入重试',response.status_code if response.status_code in {403,404,409,413,422} else 502)
                if not isinstance(result,dict) or 'token' in result:raise service.DomainError('框架编辑响应无效',502)
                return result
    except (httpx.HTTPError,OSError) as error:raise service.DomainError('框架服务连接中断；输入已保留，重试前会核对原保存记录',503) from error
    except (ValueError,KeyError,TypeError) as error:raise service.DomainError('框架编辑响应无效；输入已保留',502) from error

import pytest
from fastapi.testclient import TestClient
from workbench import api,service

ID='ae2d07a1-02f0-5a19-b650-45125b12a9d5'
BASE='/api/browser/production/'+ID+'/path'

@pytest.fixture
def client():
    previous=api.app.dependency_overrides.copy()
    api.app.dependency_overrides[api.reviewer]=lambda:{'role':'reviewer'}
    yield TestClient(api.app,base_url='http://127.0.0.1',client=('127.0.0.1',51001))
    api.app.dependency_overrides.clear()
    api.app.dependency_overrides.update(previous)

def test_path_metadata_delegates_exact_record_and_product(client,monkeypatch):
    calls=[]
    monkeypatch.setattr(api.framework_path,'get',lambda *args:calls.append(args) or {'available':False,'status':'not_started'})
    result=client.get(BASE,params={'product_id':'productA'})
    assert result.status_code==200
    assert result.json()['status']=='not_started'
    assert calls==[(ID,'productA')]

def test_range_inline_audio_and_download_archive(client,monkeypatch,tmp_path):
    contents=b'RIFF0123456789'
    wav=tmp_path/'S001.wav';wav.write_bytes(contents)
    archive=tmp_path/'project.zip';archive.write_bytes(b'PK123')
    calls=[]
    def choose(identifier,product,artifact):
        calls.append((identifier,product,artifact))
        return archive if artifact=='project' else wav
    monkeypatch.setattr(api.framework_path,'file',choose)
    result=client.get(BASE+'/files/processed-S001?product_id=productA',headers={'Range':'bytes=0-3'})
    assert result.status_code==206 and result.content==b'RIFF'
    assert result.headers['content-type']=='audio/wav'
    assert result.headers['content-disposition'].startswith('inline;')
    assert result.headers['cache-control']=='no-store'
    result=client.get(BASE+'/files/project?product_id=productA')
    assert result.headers['content-type']=='application/zip'
    assert result.headers['content-disposition'].startswith('attachment;')
    assert calls[0]==(ID,'productA','processed-S001')

def test_domain_failure_is_not_returned_as_successful_file(client,monkeypatch):
    def missing(*args):raise service.DomainError('交付记录不完整',409)
    monkeypatch.setattr(api.framework_path,'file',missing)
    result=client.get(BASE+'/files/preview?product_id=productA')
    assert result.status_code==409 and '不完整' in result.json()['detail']

def test_new_endpoints_require_review_role(client,monkeypatch):
    api.app.dependency_overrides.pop(api.reviewer)
    def denied():raise service.DomainError('需要审核权限',403)
    api.app.dependency_overrides[api.current_user]=denied
    for suffix in ['', '/files/project']:
        assert client.get(BASE+suffix+'?product_id=productA').status_code==403

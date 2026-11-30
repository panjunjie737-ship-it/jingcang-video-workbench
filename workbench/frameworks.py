import json
import re
import time
from datetime import datetime, timezone
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from . import service

SOURCE_URL = 'http://127.0.0.1:64329'
MAX_RESPONSE_BYTES = 1024 * 1024
Identifier = Annotated[str, Field(pattern=r'^[A-Za-z0-9_-]{1,160}$')]
Revision = Annotated[str, Field(pattern=r'^[a-f0-9]{64}$')]
ContentText = Annotated[str, Field(max_length=4000)]


class Contract(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


class Metadata(Contract):
    protocol_version: Literal[1]
    source_system: Literal['product-framework']
    source_kind: Literal['saved_cache','workbench']
    source_updated_at: str | None
    stale: bool
    is_demo: bool

    @field_validator('source_updated_at')
    @classmethod
    def timestamp_with_zone(cls, value):
        if value is not None and datetime.fromisoformat(value.replace('Z', '+00:00')).utcoffset() is None:
            raise ValueError('source timestamp needs timezone')
        return value


class Reference(Contract):
    source_id: Identifier | None
    start: float | None
    end: float | None
    duration: float | None
    status: Literal['verified', 'unverified', 'invalid', 'missing']

    @model_validator(mode='after')
    def verify_bounds(self):
        if self.status == 'verified' and (
            self.source_id is None or self.start is None or self.end is None or self.duration is None
            or self.start < 0 or self.end <= self.start or self.end > self.duration
        ):
            raise ValueError('verified reference is out of bounds')
        return self


class Requirement(Contract):
    requirement_id: Identifier
    role: Annotated[str, Field(max_length=200)]
    original_language: Annotated[str, Field(max_length=100)]
    script_original: ContentText
    script_zh: ContentText
    script_th: ContentText
    visual_description: ContentText
    replacement_description: ContentText
    material_description: ContentText
    edit_notes: ContentText
    reference: Reference
    must_include: list[ContentText] = Field(max_length=50)
    must_exclude: list[ContentText] = Field(max_length=50)
    completeness: ContentText | None
    minimum_seconds: Annotated[float, Field(gt=0, le=3600)] | None
    target_seconds: Annotated[float, Field(gt=0, le=3600)] | None
    maximum_seconds: Annotated[float, Field(gt=0, le=3600)] | None
    confirmed: bool

    @model_validator(mode='after')
    def duration_order(self):
        values = [self.minimum_seconds, self.target_seconds, self.maximum_seconds]
        present = [value for value in values if value is not None]
        if present != sorted(present):
            raise ValueError('invalid duration preference order')
        return self


class Framework(Metadata):
    framework_id: Identifier
    name: Annotated[str, Field(max_length=300)]
    declared_version: Annotated[str, Field(max_length=100)]
    is_current: bool
    revision: Revision
    product_ids: list[Identifier] = Field(min_length=1, max_length=100)
    source_ids: list[Identifier] = Field(max_length=100)
    review_status: Literal['approved', 'pending']
    requirements: list[Requirement] = Field(max_length=100)

    @model_validator(mode='after')
    def identity_integrity(self):
        for identifiers in [self.product_ids, self.source_ids, [item.requirement_id for item in self.requirements]]:
            if len(identifiers) != len(set(identifiers)):
                raise ValueError('duplicate identity')
        if any(item.reference.source_id is not None and item.reference.source_id not in self.source_ids for item in self.requirements):
            raise ValueError('reference belongs to another source')
        return self


class FrameworkSummary(Contract):
    framework_id: Identifier
    name: Annotated[str, Field(max_length=300)]
    revision: Revision
    review_status: Literal['approved', 'pending']
    requirement_count: int = Field(ge=0, le=100)


class Catalog(Metadata):
    product_id: Identifier
    total: int = Field(ge=0, le=10000)
    offset: int = Field(ge=0, le=10000)
    limit: int = Field(ge=1, le=20)
    items: list[FrameworkSummary] = Field(max_length=20)

    @model_validator(mode='after')
    def paging_integrity(self):
        identifiers = [item.framework_id for item in self.items]
        expected = max(0, min(self.limit, self.total - self.offset))
        if len(identifiers) != len(set(identifiers)) or len(self.items) != expected:
            raise ValueError('invalid catalog page')
        return self


class PreviewInput(Contract):
    material_product_id: Identifier
    source_product_id: Identifier
    framework_id: Identifier
    expected_revision: Revision
    mapping_confirmed: bool = False


def _client():
    return httpx.Client(trust_env=False, follow_redirects=False, timeout=5, headers={'Connection': 'close'})


def fetch_contract(path, params, model):
    from . import native_library
    if native_library.enabled():return model.model_validate(native_library.contract(path,params))
    started = time.monotonic()
    try:
        with _client() as client, client.stream('GET', SOURCE_URL + path, params=params) as response:
            if response.status_code in {404, 409}:
                raise service.DomainError('源框架不存在或版本已变化，请重新核对', response.status_code)
            if response.status_code != 200:
                raise service.DomainError('框架只读接口未就绪；没有触发刷新或处理', 502)
            if response.headers.get('content-type', '').split(';')[0].strip() != 'application/json':
                raise service.DomainError('框架接口响应格式无效', 502)
            payload = bytearray()
            for chunk in response.iter_bytes(chunk_size=16384):
                payload.extend(chunk)
                if len(payload) > MAX_RESPONSE_BYTES or time.monotonic() - started > 5:
                    raise service.DomainError('框架接口响应过大或超时', 502)
            return model.model_validate(json.loads(payload))
    except (httpx.HTTPError, OSError) as error:
        raise service.DomainError('框架服务不可达；未尝试启动服务或读取源数据库', 503) from error
    except (ValidationError, ValueError, RecursionError) as error:
        raise service.DomainError('框架接入契约校验失败；未保存或执行', 502) from error


def is_stale(metadata):
    if metadata.source_kind=='workbench':return metadata.stale
    if metadata.stale or metadata.source_updated_at is None:
        return True
    timestamp = datetime.fromisoformat(metadata.source_updated_at.replace('Z', '+00:00'))
    age = (datetime.now(timezone.utc) - timestamp).total_seconds()
    return age < 0 or age > 3600


def catalog(source_product_id, offset=0, limit=20):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,160}', source_product_id) or not 0 <= offset <= 10000 or not 1 <= limit <= 20:
        raise service.DomainError('源产品或分页参数无效', 422)
    result = fetch_contract('/api/integration/v1/frameworks', {'product_id': source_product_id, 'offset': offset, 'limit': limit}, Catalog)
    if (result.product_id, result.offset, result.limit) != (source_product_id, offset, limit):
        raise service.DomainError('源产品或分页响应不匹配', 502)
    result.stale = is_stale(result)
    return result.model_dump()


def preview(body):
    service.product(body.material_product_id)
    framework = fetch_contract('/api/integration/v1/frameworks/' + body.framework_id, {'revision': body.expected_revision}, Framework)
    if framework.framework_id != body.framework_id or framework.revision != body.expected_revision:
        raise service.DomainError('框架身份或版本不匹配', 409)
    if body.source_product_id not in framework.product_ids:
        raise service.DomainError('框架不属于指定源产品；未自动按名称匹配', 409)
    framework.stale = is_stale(framework)
    blockers = []
    if not body.mapping_confirmed:
        blockers.append('mapping_required')
    if framework.stale:
        blockers.append('source_stale')
    if framework.is_demo:
        blockers.append('demo_not_production')
    if framework.review_status != 'approved':
        blockers.append('framework_review_required')
    if not framework.is_current:
        blockers.append('historical_framework')
    if not framework.requirements:
        blockers.append('requirements_missing')
    if any(not item.confirmed for item in framework.requirements):
        blockers.append('requirements_confirmation_required')
    if any(item.reference.status != 'verified' for item in framework.requirements):
        blockers.append('reference_verification_required')
    if any(not item.role.strip() or not item.material_description.strip() or not item.completeness or not item.completeness.strip() for item in framework.requirements):
        blockers.append('visual_requirements_incomplete')
    return {
        'status': 'blocked' if blockers else 'validated_preview',
        'persisted': False, 'can_start_processing': False,
        'material_product_id': body.material_product_id, 'source_product_id': body.source_product_id,
        'mapping_scope': 'this_preview_only', 'blockers': blockers,
        'framework': framework.model_dump()
    }

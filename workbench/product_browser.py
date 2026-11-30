"""Read-only product-first navigation. No name-based association or writes."""
import time

import httpx
from pydantic import Field, model_validator

from . import db, frameworks, service


class Product(frameworks.Contract):
    product_id: frameworks.Identifier
    name: str = Field(max_length=300)
    category: str = Field(max_length=200)
    grade: str = Field(max_length=100)
    description: str = Field(max_length=4000)
    specification: str = Field(max_length=4000)
    source_row: int | None = Field(ge=2)
    has_image: bool
    revision: frameworks.Revision
    framework_count: int = Field(ge=0,le=10000)
    approved_framework_count: int = Field(ge=0,le=10000)

    @model_validator(mode='after')
    def counts(self):
        if self.approved_framework_count > self.framework_count:
            raise ValueError('approved count exceeds total')
        return self


class Products(frameworks.Metadata):
    total: int = Field(ge=0,le=10000)
    offset: int = Field(ge=0,le=10000)
    limit: int = Field(ge=1,le=100)
    items: list[Product] = Field(max_length=100)

    @model_validator(mode='after')
    def page(self):
        ids=[p.product_id for p in self.items]
        if len(ids)!=len(set(ids)) or len(ids)!=max(0,min(self.limit,self.total-self.offset)):
            raise ValueError('incomplete or duplicate product page')
        return self


class ProductDetail(frameworks.Metadata):
    product: Product


def materials(product_id):
    product=service.product(product_id)
    counts={row['status']:row['n'] for row in db.rows("SELECT status,count(*) n FROM assets WHERE product_id=? AND quality<>'archived' GROUP BY status",(product_id,))}
    return {'id':product['id'],'name':product['name'],'revision':product['revision'],'counts':counts,'categories':[x['name'] for x in product['config']['categories']]}


def association(source_id):
    rows=db.rows("SELECT material_product_id FROM framework_mappings WHERE source_system='product-framework' AND source_product_id=? AND mapping_status='confirmed'",(source_id,))
    return materials(rows[0]['material_product_id']) if rows else None


def catalog(offset=0,limit=100):
    result=frameworks.fetch_contract('/api/integration/v1/products',{'offset':offset,'limit':limit},Products)
    if (result.offset,result.limit)!=(offset,limit):raise service.DomainError('产品分页响应不匹配',502)
    result.stale=frameworks.is_stale(result)
    payload=result.model_dump()
    for item in payload['items']:item['material']=association(item['product_id'])
    return payload


def detail(source_id):
    result=frameworks.fetch_contract('/api/integration/v1/products/'+source_id,{},ProductDetail)
    if result.product.product_id!=source_id:raise service.DomainError('产品身份不匹配',502)
    result.stale=frameworks.is_stale(result)
    payload=result.model_dump();payload['product']['material']=association(source_id)
    return payload


def framework(source_id,framework_id,revision):
    result=frameworks.fetch_contract('/api/integration/v1/frameworks/'+framework_id,{'revision':revision},frameworks.Framework)
    if result.framework_id!=framework_id or result.revision!=revision or source_id not in result.product_ids:
        raise service.DomainError('框架不属于当前产品或版本已变化',409)
    result.stale=frameworks.is_stale(result)
    return {'framework':result.model_dump(),'material':association(source_id),'can_start_processing':False}


def unlinked_materials():
    rows=db.rows("SELECT id FROM products WHERE id NOT IN (SELECT material_product_id FROM framework_mappings WHERE source_system='product-framework' AND mapping_status='confirmed') ORDER BY created")
    return {'items':[materials(row['id']) for row in rows]}


def image(source_id):
    from . import native_library
    if native_library.enabled():return native_library.image(source_id)
    try:
        started=time.monotonic()
        with frameworks._client() as client,client.stream('GET',frameworks.SOURCE_URL+'/api/integration/v1/products/'+source_id+'/image') as response:
            if response.status_code!=200:raise service.DomainError('产品图片不可用',404 if response.status_code==404 else 502)
            mime=response.headers.get('content-type','').split(';')[0]
            if mime not in {'image/png','image/jpeg'}:raise service.DomainError('产品图片格式无效',502)
            data=bytearray()
            for chunk in response.iter_bytes(16384):
                data.extend(chunk)
                if len(data)>3*1024*1024 or time.monotonic()-started>5:raise service.DomainError('产品图片过大或超时',502)
            if not data:raise service.DomainError('产品图片为空',502)
            return bytes(data),mime
    except (httpx.HTTPError,OSError) as error:
        raise service.DomainError('产品图片来源不可达',503) from error

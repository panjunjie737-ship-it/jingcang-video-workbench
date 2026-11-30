import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid

import httpx
from playwright.sync_api import sync_playwright

from workbench.settings import ROOT


def main():
    workspace=ROOT/'data'/'validation'/('browser-'+uuid.uuid4().hex[:8])
    workspace.mkdir(parents=True)
    environment=dict(os.environ,MATERIAL_DATA=str(workspace),MATERIAL_LOCAL_NO_AUTH='0',PYTHONUTF8='1')
    log=(workspace/'server.log').open('w',encoding='utf-8')
    server=subprocess.Popen([sys.executable,'-m','uvicorn','workbench.api:app','--host','127.0.0.1','--port','8766'],
                            cwd=ROOT,env=environment,stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        for _ in range(30):
            try:
                if httpx.get('http://127.0.0.1:8766/api/bootstrap').status_code==200:break
            except httpx.HTTPError:pass
            time.sleep(.3)
        with sync_playwright() as browser_runtime:
            browser=browser_runtime.chromium.launch(executable_path=r'C:\Program Files\Google\Chrome\Application\chrome.exe',headless=True)
            page=browser.new_page(viewport={'width':1440,'height':1000},device_scale_factor=1)
            errors=[]
            page.on('pageerror',lambda error:errors.append(str(error)))
            page.goto('http://127.0.0.1:8766')
            page.get_by_role('heading',name='建立你的素材工作台').wait_for()
            page.screenshot(path=str(workspace/'01-setup.png'),full_page=True)
            page.locator('#auth-form [name=name]').fill('validation_admin')
            page.locator('#auth-form [name=password]').fill(secrets.token_urlsafe(24))
            page.get_by_role('button',name='创建管理员并进入').click()
            page.get_by_role('heading',name='你的素材库，从这里开始').wait_for()
            page.locator('main').get_by_role('button',name='新建产品').click()
            page.locator('#product-form [name=name]').fill('测试产品（浏览器验收）')
            page.get_by_role('button',name='创建产品',exact=True).click()
            page.get_by_role('heading',name='让素材，随时可用。').wait_for()
            page.screenshot(path=str(workspace/'02-library-empty.png'),full_page=True)
            pipeline_report=json.loads((ROOT/'data'/'pipeline-validation.json').read_text(encoding='utf-8'))
            from pathlib import Path
            pipeline_data=Path(pipeline_report['export_path']).parents[2]
            origin=sqlite3.connect(pipeline_data/'catalog.sqlite3')
            origin.row_factory=sqlite3.Row
            origin_assets=[dict(row) for row in origin.execute('SELECT * FROM assets')]
            origin_source=dict(origin.execute('SELECT * FROM sources LIMIT 1').fetchone())
            origin.close()
            media=workspace/'media'
            media.mkdir()
            source_path=media/'source.mp4'
            shutil.copy2(origin_source['path'],source_path)
            product_id=page.request.get('http://127.0.0.1:8766/api/products').json()[0]['id']
            connection=sqlite3.connect(workspace/'catalog.sqlite3')
            connection.execute('INSERT INTO sources VALUES(?,?,?,?,?,?)',(origin_source['id'],str(source_path),'validation-only','合成测试图.mp4',source_path.stat().st_size,origin_source['created']))
            for index,asset in enumerate(origin_assets):
                clip=media/(str(index)+'.mp4')
                thumb=media/(str(index)+'.jpg')
                shutil.copy2(asset['path'],clip)
                shutil.copy2(asset['thumbnail'],thumb)
                asset.update(id=uuid.uuid4().hex,product_id=product_id,job_id=None,path=str(clip),thumbnail=str(thumb),status='pending',revision=1)
                connection.execute('INSERT INTO assets('+','.join(asset)+') VALUES('+','.join('?' for _ in asset)+')',list(asset.values()))
            connection.commit()
            connection.close()
            page.reload()
            page.locator('.asset-card').first.wait_for()
            assert page.locator('.asset-card').count()==3
            page.screenshot(path=str(workspace/'05-library-videos.png'),full_page=True)
            page.locator('[data-preview]').first.click()
            page.locator('video').wait_for()
            page.wait_for_function('() => document.querySelector("video").readyState >= 2')
            page.wait_for_function('() => document.querySelector("video").currentTime > 0')
            page.screenshot(path=str(workspace/'06-review-player.png'),full_page=True)
            page.get_by_role('button',name='保存审核结果').click()
            page.wait_for_function('() => document.querySelectorAll(".asset-card").length === 2')
            page.locator('#select-all').check()
            page.locator('[data-batch=approved]').click()
            page.get_by_role('heading',name='这里还没有镜头').wait_for()
            page.locator('nav [data-nav=publish]').click()
            page.get_by_role('heading',name='审核完成，再交给下游。').wait_for()
            page.once('dialog',lambda dialog:dialog.accept())
            page.locator('[data-action=publish]').click()
            page.get_by_role('heading',name='每一步处理，都看得见。').wait_for()
            os.environ['MATERIAL_DATA']=str(workspace)
            from workbench import db, worker
            pending=db.rows('SELECT * FROM jobs WHERE status=?',('queued',))
            assert len(pending)==1
            worker.run_job(pending[0])
            assert db.rows('SELECT status FROM jobs')[0]['status']=='completed'
            for destination,heading in [('import','原片进来，好镜头留下。'),('tasks','每一步处理，都看得见。'),('publish','审核完成，再交给下游。'),('settings','团队协作，有序可控。')]:
                page.locator('nav [data-nav='+destination+']').click()
                page.get_by_role('heading',name=heading).wait_for()
            page.screenshot(path=str(workspace/'03-settings.png'),full_page=True)
            page.set_viewport_size({'width':390,'height':844})
            page.locator('nav [data-nav=library]').click()
            page.get_by_role('heading',name='让素材，随时可用。').wait_for()
            assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth'), 'mobile horizontal overflow'
            page.screenshot(path=str(workspace/'04-mobile.png'),full_page=True)
            assert not errors,errors
            browser.close()
        report={'passed':True,'screenshots':str(workspace),'javascript_errors':errors,'mobile_width':390,
                'flows':['setup','login','create_product','video_cards','actual_playback','single_review','batch_review','publish_folder','import','tasks','settings','responsive']}
        from workbench.service import atomic_json
        atomic_json(ROOT/'data'/'browser-validation.json',report)
        print(json.dumps(report,ensure_ascii=False,indent=2))
    finally:
        server.terminate()
        server.wait(timeout=15)
        log.close()


if __name__=='__main__':
    main()

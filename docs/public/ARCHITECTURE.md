# 部署架构

## 为什么不能只用 GitHub Pages

镜仓包含 FastAPI、SQLite、FFmpeg、语音与视觉任务、文件上传、任务恢复和 CapCut 本机草稿写入。GitHub Pages 只能发布静态网页，不能运行这些后端任务。GitHub 在本项目中负责源码、版本、自动测试和发布包，生产主机负责运行服务。

## 推荐拓扑

```text
GitHub public repository
  └─ Actions: public audit → tests → source artifact
                         │
                         ▼
Windows production host (HTTPS reverse proxy + FastAPI + worker)
  ├─ persistent data/database (outside repository)
  ├─ shared media/object storage mount
  └─ model/API credentials (environment only)
                         │
             authenticated HTTPS API
                         │
        ┌────────────────┴────────────────┐
        ▼                                 ▼
Browser users                    Windows local execution endpoints
shared workflow                  local media + CapCut import/export
```

## 模块落点

| 能力 | 公网服务 | 本地执行端 | GitHub |
|---|---:|---:|---:|
| 产品、框架、文案、审核、任务状态 | 是 | 浏览器使用 | 源码与测试 |
| 翻译/配音 API 调用 | 是，密钥用环境变量 | 可选本地备用 | 不保存密钥 |
| FFmpeg、视觉模型、OCR | Windows 主机或本地执行端 | 是 | 仅代码与模型说明 |
| 本机盘符素材 | 否 | 是 | 不上传素材 |
| CapCut 草稿发现、导入、打开验收 | 否 | 是 | 仅代码 |
| 团队框架共享 | 是 | 是 | 不保存业务数据 |

## 数据边界

仓库永远不跟踪 `settings.json`、`.env`、`data/`、`backups/`、`deliveries/`、`integrations/`、内部状态文档和模型权重。生产环境升级只替换代码，数据目录和配置独立持久化。

## 扩展顺序

1. 公开源码、CI 与发布包。
2. 独立 Windows 主机、域名、HTTPS、账号与备份。
3. 将素材存储迁移到受控共享盘或对象存储。
4. 为同事电脑提供带设备身份的本地执行端，负责本机媒体与 CapCut。
5. 压测任务队列与媒体吞吐后，再开放多人批量生产。

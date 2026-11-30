# 公网部署

## GitHub 默认域名入口

项目的公开说明与下载入口由 GitHub Pages 托管：

`https://panjunjie737-ship-it.github.io/jingcang-video-workbench/`

推送 `main` 中的 `site/` 或 Pages 工作流后，GitHub Actions 会自动更新该地址，不需要购买或配置独立域名。GitHub Pages 只托管静态入口，不能运行 FastAPI、FFmpeg、视觉模型或 CapCut，也不能访问同事电脑的盘符。完整处理能力仍由 Windows 本机工作台提供。

## 上线前提

- 一台独立 Windows 主机或虚拟机。不要把公开仓库的自动化任务直接接到装有公司素材和个人凭证的电脑。
- 域名与 HTTPS 反向代理（Caddy、IIS 或 Nginx）。
- 独立持久化目录：数据、素材挂载、备份和媒体引擎都放在仓库目录之外。
- 生产配置必须 `MATERIAL_LOCAL_NO_AUTH=0`、`MATERIAL_SECURE_COOKIE=1`，并设置准确的 `MATERIAL_ALLOWED_HOSTS`。

## 首次安装

1. 克隆公开仓库到生产主机。
2. 复制 `settings.example.json` 为 `settings.json`；真实路径保留在服务器，禁止提交。
3. 按 `.env.example` 设置服务账号的系统环境变量。
4. 创建 Python 3.12 虚拟环境并安装依赖。
5. 在反向代理开放前，从服务器本机访问 `/api/setup` 创建首个管理员。否则首个公网访问者可能抢先初始化管理员。
6. 启动 FastAPI 与 worker，仅监听 `127.0.0.1:8767`；让 HTTPS 反向代理对外提供服务。
7. 验证登录、退出、上传限制、素材 Range 请求、任务恢复、备份恢复和日志不含凭证。

## Codex 更新到公网

每次推送 `main` 后，GitHub Actions 会执行公开仓库审计和核心测试，并生成源代码发布包。生产主机可用任务计划程序定期运行 `deploy/windows/pull-and-verify.ps1`：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\deploy\windows\pull-and-verify.ps1 `
  -RepositoryRoot D:\jingcang-app `
  -Python D:\jingcang-app\.venv\Scripts\python.exe `
  -ServiceName JingcangWorkbench
```

该脚本只接受 `main` 的 fast-forward 更新；更新后先做公开审计和核心测试，全部通过才重启指定服务。`settings.json` 和 `data/` 不属于 Git，因此不会被覆盖。

## 仍需人工提供的生产条件

仓库可以立即公开，但真正的公网 URL 还需要生产主机、域名和证书。GitHub 本身不会运行 FastAPI、FFmpeg 或 CapCut，也不能读取各同事电脑的本机素材。

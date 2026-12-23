# 公网部署

## GitHub 默认域名入口

项目的公开说明与下载入口由 GitHub Pages 托管：

`https://panjunjie737-ship-it.github.io/jingcang-video-workbench/`

推送 `main` 中的 `site/` 或 Pages 工作流后，GitHub Actions 会自动更新该地址，不需要购买或配置独立域名。GitHub Pages 只托管静态入口，不能运行 FastAPI、FFmpeg、视觉模型或 CapCut，也不能访问同事电脑的盘符。完整处理能力仍由 Windows 本机工作台提供。

## 当前无独立域名的在线试运行

GitHub 页面 `https://panjunjie737-ship-it.github.io/jingcang-video-workbench/` 已提供“打开在线镜仓”入口。实际工作台运行在现有 Windows 后台，通过 Tailscale Funnel 发布为 `https://pc-202606171105.tailfad752.ts.net/`。浏览器用户不必安装镜仓源码；独立 HTTPS 入口仅代理本机 `127.0.0.1:8768`，使用已有员工账号登录，安全 Cookie，匿名业务 API 返回 401。局域网 `192.168.5.10:8767` 继续独立运行，不通过 Funnel 暴露。两入口共享同一数据库和素材目录，后台 worker 只有一份。

Tailscale 后台连接、Windows 主机和镜仓任务必须保持运行。公网地址能够访问登录页，不等于已经验证所有员工的真实账号登录、远程上传、长任务和 CapCut 本机导入；这些要按实际用户设备验收。服务器不能直接读取同事电脑的盘符，CapCut 本机导入仍由该电脑执行。

## 长期生产上线前提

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

## 个人电脑自动同步

第一版只在个人 Windows 电脑运行时，应使用 `git clone` 安装仓库，而不是只下载 ZIP。完成 Python 环境和 `settings.json` 配置后，双击 `安装自动更新.cmd`。它会为当前 Windows 用户创建 `Jingcang Auto Update` 计划任务：登录 Windows 时检查一次，并在每天 04:00、电脑空闲时再次检查。

自动更新遵循以下顺序：

1. 获取远端 `main`，拒绝非快进更新和本地未提交修改。
2. 确认目标提交的 GitHub `public-ci` 已成功。
3. 在临时 Git worktree 中执行脱敏审计和本机部署测试。
4. 验证通过后才快进本地版本并重启本机工作台。
5. 把结果写入 `data/update-status.json`。

`settings.json`、`data/`、本机素材和 CapCut 草稿都不在 Git 中，不会随源码更新被覆盖。正在开发源码时不要在该生产副本启用自动更新；自动更新会拒绝包含未提交修改的工作区。

## 第一阶段：主电脑作为局域网中央服务器

同一可信局域网中的同事可以直接用浏览器访问主电脑，不需要安装源码、Python、Git 或 FFmpeg。主电脑仍负责视频处理、共享数据库和素材目录。

1. 先以本机认证模式启动，在 `http://127.0.0.1:8767` 创建首个管理员；首次管理员只能从服务器本机创建。
2. 双击 `部署中央服务器.cmd`。脚本只选择 RFC1918 私有 IPv4 地址，强制启用账号登录，并注册当前用户登录时自动启动的计划任务。
3. 如果 Windows 防火墙阻止访问，只为“专用网络”开放 TCP 8767，不开放到公网配置文件。
4. 同事访问脚本显示的地址，例如 `http://192.168.5.10:8767/`，由管理员在“团队与设置”创建审核员或只读成员账号。

这一步是可信局域网试运行，不是公网部署。跨网络使用必须增加 HTTPS 反向代理或零信任隧道，并把 `MATERIAL_SECURE_COOKIE` 设为 `1`。

## 仍需人工提供的生产条件

仓库可以立即公开，但真正的公网 URL 还需要生产主机、域名和证书。GitHub 本身不会运行 FastAPI、FFmpeg 或 CapCut，也不能读取各同事电脑的本机素材。

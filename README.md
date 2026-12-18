# 镜仓（Jingcang）视频制作工作台

镜仓把对标视频提取、文案整理与泰语转译、口播生成、音画对齐、产品素材库、审核、母版制作和 CapCut 工程交付串成一个可追踪的工作流。

> 当前版本是 **Windows 本地优先的开发者预览版**。公开仓库不包含素材、数据库、账号、API Key、历史任务、工程包或大型模型权重。直接把本机免登录模式暴露到公网是不安全的。

项目公开入口：[GitHub Pages](https://panjunjie737-ship-it.github.io/jingcang-video-workbench/)。该页面使用 GitHub 默认域名，提供版本状态、源码下载和本地安装路径；完整视频工作流仍在 Windows 本机运行。

## 部署形态

- **个人本机**：完整支持本机视频路径、FFmpeg/视觉模型、CapCut 草稿导入。
- **受信任局域网**：每台电脑首次从已启用员工中选择本人身份，浏览器保存 HttpOnly 设备凭证；以后免密码进入，审核、框架和飞书回流仍按真实员工归属。员工停用后原绑定立即失效。
- **团队公网服务**：共享产品、框架、文案、审核和任务状态；必须启用账号、HTTPS、可信域名和持久化数据目录。
- **同事电脑执行端**：访问本机素材并完成 CapCut 导入。公网服务器不能直接读取同事电脑的盘符。

完整边界与上线步骤见 [部署说明](docs/public/DEPLOYMENT.md) 和 [架构说明](docs/public/ARCHITECTURE.md)。

飞书作为下游管理看板时，按 [飞书回流配置](docs/FEISHU_BACKFLOW.md) 建立框架记录表与每日工作表；它不会替代或修改镜仓生产流程。

## 本地启动

1. 安装 Python 3.12、Node.js 和镜仓媒体引擎。
2. `copy settings.example.json settings.json`，按本机目录修改 `engine` 与 `source_roots`。
3. 创建虚拟环境并安装 `requirements.txt`；需要视觉功能时再安装对应可选依赖和模型。
4. 运行 `启动工作台.cmd`，打开 `http://127.0.0.1:8767`。
5. 需要跟随 Codex 的 `main` 自动更新时，使用 `git clone` 安装并双击 `安装自动更新.cmd`；验证通过的更新会在登录或每日空闲时自动应用。

`settings.json`、`.env`、`data/`、素材和工程输出都被排除在 Git 之外。提交前运行：

```powershell
.venv\Scripts\python.exe scripts\public_repo_audit.py
```

## 开源许可

项目自有代码使用 Apache-2.0。第三方模型与依赖保留各自许可证；大型模型权重不随仓库分发。

---

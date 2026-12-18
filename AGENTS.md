# 好好说 Saywell

Windows 语音输入工具（Python 3.12 + PySide6）：按住快捷键说话，本地模型识别，再用用户自选的 AI 服务整理成干净的文字，直接输入到光标处；还有会议记录与纪要、划词翻译、成就和使用统计。面向普通 Windows 用户免费发布，代码公开在 GitHub `hyt0019/saywell`，当前版本见 `pyproject.toml`。

## 怎么跑

需要 python.org 的 Python 3.12（别用被其他工具改过的运行时，打包后会连不上网，原因见 `docs/DEVELOPMENT.md`）。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest              # 普通测试不联网、不读 Key
.\.venv\Scripts\python.exe -m ruff check src tests scripts
.\.venv\Scripts\python.exe -m saywell.app         # 运行
```

- 打包：`scripts/build.ps1` 生成便携版 `dist/Saywell/`；`scripts/build_installer.ps1` 跑测试、打包并生成安装包和签名的 `update.json`。从 Bash 用 `powershell -File` 调用。
- 用户平时从 `dist` 运行（`启动好好说.cmd`），打包前先关掉它，打包后再打开。
- 发版步骤见 `docs/DEVELOPMENT.md`「发布安装包」「更新」两节。
- CI：`.github/workflows/tests.yml` 在 Windows 上跑 ruff 和 pytest。

## 目录

- `src/saywell/`：程序本体。`app.py` 主窗口和听写流程；`ui.py` 设置、模型窗口等界面；`windows.py` 快捷键、键盘钩子、自动粘贴和剪贴板；`asr.py`、`llama.py`、`models.py` 本地识别引擎和模型下载校验；`cleanup.py` 调 AI 整理文字；`meeting.py`、`meeting_ui.py`、`minutes.py`、`export.py` 会议记录、纪要和导出；`selection.py`、`translation_ui.py`、`translate_page.py` 划词翻译和翻译页；`capture.py` 录制某个应用的声音；`updates.py`、`signing.py`、`announcement.py` 自动更新、签名校验和更新公告；`achievements*.py`、`stats.py`、`dashboard.py` 成就和统计；`theme.py`、`brand.py`、`icons.py` 主题、图标和配色。
- `tests/`：pytest，部分测试会用到真实的系统剪贴板。
- `scripts/`：打包、发布到腾讯云 COS（`publish_cos.py`）、签名更新清单（`sign_update.py`）、界面截图、私密文件检查等脚本。
- `installer/`：Inno Setup 安装脚本。
- `docs/`：`USER_GUIDE.md` 用户手册，`DEVELOPMENT.md` 开发说明（各模块的设计和原因写在这里），`releases/vX.md` 每版发布说明（第一级条目会成为应用内更新公告），`VALIDATION.md` 早期验证记录。
- 不入库的本地目录：`models/` 语音模型，`private/`、`示例语音/` 私人素材和录音，`build/`、`dist/`、`release/`、`artifacts/` 构建产物，`教程/`、`待加字幕视频/` 等宣传素材。
- 官网和图文使用说明是另一个仓库 `D:\saywell-site`，部署到 https://saywell.hyt0019.com 。

## 项目规则

- 产品名是「好好说」，英文名 Saywell（2026-10-17 起）。旧名「更好的语音输入」、BetterVoiceInput 只留在迁移旧数据的代码里。
- 模型、API Key、用户录音和私人素材不进仓库（`.gitignore` 已覆盖，根目录的 `deepseek api key.txt` 是开发用 Key）。提交前可以运行 `scripts/verify_private_files.py` 检查。
- 代码、注释、commit message 用英文，commit 用 `feat:`、`fix:`、`docs:`、`test:`、`release:` 这类前缀；界面文字和文档用中文。
- 用户能看到的行为有改动时，同步改 `docs/USER_GUIDE.md`；涉及设计和原因的写进 `docs/DEVELOPMENT.md`。官网的图文说明在 `D:\saywell-site`，需要时一起改。
- 做完一个测试通过的小改动，可以直接提交并推送到 `origin/main`（用户 2026-11-03 定）。发版（改版本号、上传 COS、GitHub Release、更新官网）会推送给所有用户，要先问用户。
- 界面要美观、和现有风格一致：改了界面就截图检查（`scripts/capture_ui.py`），浅色和深色主题都要看。

## 协作约定

- 回复用简体中文，长任务结束后的总结汇报也一样（用户多次因为汇报变成英文而要求“说中文”，最近一次 2026-12-18）
- 推送以外的对外或难以撤销的操作（改远程设置、在 issue 上评论或关闭、花钱的云服务），先问用户
- commit 和文档里不加 AI 署名（仓库公开，用户不希望 Claude 出现在 Contributors 里）

## 项目记忆（所有 AI 助手通用）

本项目的长期记忆放在项目根目录的 `.memory/`，Claude Code、Codex 和其他助手共用同一份。`.memory/` 默认不提交进 git（已写进 `.gitignore`）；和用户约定过随仓库提交的项目，会在「项目规则」里写明。Claude Code 会自动加载它；其他助手开始工作前先读 `.memory/MEMORY.md` 索引，和任务相关的条目再打开对应文件。

- 结构：`MEMORY.md` 是索引，每条记忆一行 `- [标题](文件名.md) — 一句话说明`，不写 frontmatter，不放正文，保持在 200 行以内。每条记忆单独一个文件，只记一件事：

  ```markdown
  ---
  name: <kebab-case，与文件名一致>
  description: <一行摘要，用来判断是否相关>
  metadata:
    type: user | feedback | project | reference
  ---

  <正文。feedback、project 类型在正文后加 **Why:** 和 **How to apply:** 两行。用 [[name]] 链接相关记忆>
  ```

- 类型：`user` 是用户的角色和偏好；`feedback` 是用户对做法的纠正或认可，写明原因；`project` 是进行中的工作、目标、决定、约束，日期一律写绝对日期；`reference` 是外部资源在哪（URL、服务器、看板）。
- 什么时候写：用户让你记住的；用户纠正或认可了某种做法；以后用得上、但代码和 git 历史里看不出来的背景和决定；查明了原因不明显的问题，把现象、根因和解法记成 `project`。
- 不写：读代码就知道的；AGENTS.md、README、git 历史里已经有的；只对这一次会话有用的临时状态；密钥、令牌、密码。
- 怎么写：先看索引里有没有相关条目，有就更新那个文件，不建重复的；新建、改名、删除后同步改 `MEMORY.md`；`metadata` 里不认识的字段（如 `origin`、`scaffold_sha`、`modified`）原样保留。写完在回复里说一句记了什么、记在哪个文件。
- 记忆反映的是写入时的情况，可能已经过时：里面提到的文件、命令、服务器，用之前先核实；发现错了就改掉或删掉。记忆和用户当前的要求冲突时，先问用户，不要自己决定听哪边。

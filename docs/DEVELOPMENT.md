# 开发说明

## 环境

需要 Windows 和 python.org 的 Python 3.12。模型、密钥、用户录音和本地打包产物不进入 Git 仓库。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m saywell.app
```

精确依赖版本保存在 `requirements-lock.txt`。运行 `scripts/build.ps1` 会先跑测试，再用 PyInstaller 构建目录式便携程序 `dist/Saywell/`。本地构建可双击 `启动好好说.cmd` 在托盘启动。

虚拟环境必须基于 python.org 的 Python。被其他工具改过标准库的 Python 在开发时一切正常，打包后却可能无法联网：0.3.0 就是用 Codex 自带的运行时打包的，它的 `ssl.py` 会读取一个不会被打包的证书文件，结果程序建立不了任何 HTTPS 连接。`scripts/build.ps1` 打包后会运行 `Saywell.exe --smoke`，其中会创建一次 HTTPS 客户端，失败即中止构建。

## API 与密钥

API 地址支持 Base URL（如 `https://api.example.com/v1`）或完整 `/chat/completions` 地址；模型名称使用服务商提供的 ID。DeepSeek 只是默认值。密钥按 API 地址分别保存在 Windows 凭据管理器，切换地址时需要该服务的密钥。

开发测试可将 `SAYWELL_API_KEY` 与匹配的 `SAYWELL_API_BASE_URL` 环境变量一起使用。旧 `DEEPSEEK_API_KEY` 和根目录 `deepseek api key.txt` 仅供 DeepSeek 官方接口使用。提交前可运行 `scripts/verify_private_files.py` 检查已跟踪文件中没有密钥和私有素材。

## 命令行与脚本

```powershell
.\.venv\Scripts\python.exe -m saywell.cli download-models --asr-model canary
.\.venv\Scripts\python.exe -m saywell.cli transcribe '录音.m4a' --asr-model xasr --clean --output private/result.json
.\.venv\Scripts\python.exe scripts/evaluate_text.py   # 调用真实 API，会计费
.\.venv\Scripts\python.exe scripts/capture_ui.py      # 离屏渲染界面截图到 artifacts/screenshots
```

普通 pytest 不访问网络，也不读取测试 Key。

## 图标

图标是一只折纸燕子：墨蓝的身子、一面靛蓝的折面、珊瑚色的胸口，落在象牙白的圆角底板上。它不是位图，而是 `brand.py` 里的几何图形（燕子在自己的 100×89 坐标里，按折面从后往前画），每个尺寸单独画：24 像素及以下燕子占底板更多，48 像素及以下底板边线更深（浅色任务栏上也看得清），64 像素以上燕子在纸上有一层柔和的投影。窗口和任务栏的图标由 `app_icon()` 直接画出；托盘只画燕子不画底板，深色任务栏用白色剪影，浅色任务栏用燕子本来的颜色。改了几何以后运行 `.venv\Scripts\python.exe scripts\make_icon.py`，重新生成 `assets/app.ico`（exe 和安装包图标，16～256 共 10 个尺寸）和给文档、官网用的 1024 像素 `src/saywell/assets/icon.png`。

托盘通知的标题栏按程序在 Windows 里的身份显示名字和图标。程序启动时（`startup.register_identity`，在第一个窗口之前）给自己设上 AppUserModelID `hyt0019.Saywell`，并在 `HKCU\Software\Classes\AppUserModelId\hyt0019.Saywell` 写入名字“好好说”和 `icon.png` 的路径，所以通知顶部是“好好说”和燕子。不设的话，Windows 按 exe 的路径显示“Saywell.exe”和它给这个路径缓存的图标，原地换过图标的 exe（例如 `dist` 里重新打包的、原地升级的安装版）会一直显示旧图标。通知正文旁边也是燕子（`MainWindow.notify`），只有警告保留 Windows 的警告标志。安装包的开始菜单和桌面快捷方式带同一个 ID，固定到任务栏的快捷方式和运行中的程序合成一个按钮；卸载时删除这个注册表项。

界面的颜色也从图标来，常量在 `ui.py` 开头：窗口是暖纸色 `PAPER`，卡片、输入框和菜单是更亮的 `SHEET`，文字和主按钮用墨蓝，次要的链接和选中态用靛蓝。珊瑚色只留给“正在发生”的东西：录音中卡片边缘的呼吸光、结束按钮、会议里其他参会人的声音。标题和大数字用衬线字 Saywell Serif，它是 Noto Serif SC 截取 700 字重和 GB2312 常用字后改名的子集（`assets/fonts/`，约 3 MB），由 `load_fonts()` 在启动时注册；子集里没有的生僻字由 Qt 用系统字体补上。

## 语音模型与引擎

精选模型在 `models.py` 的 `CATALOG`，扩展模型在 `PLAZA`。每个模型固定 Hugging Face 提交版本并记录每个文件的大小和哈希（LFS 文件用 SHA-256，小文件用 git blob SHA-1），`kind` 对应 `sherpa_onnx.OfflineRecognizer.from_<kind>`，`inputs` 和 `options` 是传给它的文件与参数。

下载：Hugging Face 上的文件先连 hf-mirror.com 再连 huggingface.co，GitHub 上的文件（silero_vad.onnx、llama.cpp 发布包）先连 github.com，再依次加上 `GITHUB_PROXIES` 里的加速地址前缀；内容由固定摘要校验，镜像无法替换。连不上或 HTTP 错误立即换下一个地址，传输中断带 Range 从 `<文件名>.part` 续传，同一地址连续 `RETRIES` 次没有进展才换下一个。手动取消删除 `.part`，退出程序保留，下次接着下。“导入…”用 `find_models` 按文件名和大小找出所选文件夹里的模型，`download_model` 的 `sources` 先从这些文件夹复制（边复制边算摘要），复制坏的文件再联网下载。手动放进下载位置的模型文件夹（任意名字，往下两层以内）由 `Settings.with_found_models` 找出并记进 `model_paths`，原地使用；当前模型不可用时换成找到的第一个。主窗口在启动、窗口激活和录音前发现当前模型缺失时调用它，模型窗口在激活和更改下载位置时调用，扫描只看文件名和大小，几毫秒。

`kind="llama_server"` 的模型（目前是 Qwen3-ASR Q8_0 GGUF）由 `llama.py` 运行：llama.cpp 官方 Windows CPU 发布包作为模型文件之一固定版本下载并校验，首次使用时只把 `llama-server.exe`、DLL 和许可文件解压到数据目录的 `engines/<压缩包名>/`。模型文件夹可能是从网盘拿来、只按文件名和大小认出的模型包，所以解压前先按目录里的 SHA-256 校验压缩包，不符就报错、不运行；0.8.4 及以前解压在模型文件夹里的 `llama.cpp/` 不再使用，删除模型时一并清掉。程序在 127.0.0.1 的随机端口启动 llama-server，带随机 API Key，进程放进 Windows 作业对象，程序退出或崩溃时一并结束。识别仍走 `LocalRecognizer` 的分段逻辑，每段以 WAV 通过 `/v1/chat/completions` 的 `input_audio` 发送，回答中 `<asr_text>` 之后的部分是识别文字。

GPU 加速：`AsrModel.gpu=True` 的模型（Qwen3-ASR）同时带有 llama.cpp 的 Vulkan 发布包，同样校验后解压到 `engines/` 下。设置中开启 GPU 加速后，先用 Vulkan 版加 `-ngl 999 -lv 4` 启动；只有日志里出现 `using device …` 才算用上了显卡（没有可用显卡时它照样打印“offloaded N/N layers to GPU”，不能作为依据），否则关掉它、把日志留成 `llama-server-gpu.log`，改用 CPU 版启动，并在结果下方提示一次。有独显和核显时 llama.cpp 自己选独显。Vulkan 在新机器上第一次识别要编译着色器（RTX 5080 上约 5 秒），之后由驱动缓存。卡片上的速度仍是 CPU 实测值，不写 GPU 速度。

`seconds_per_minute` 是本机实测识别 60 秒语音的耗时，卡片上统一显示为“60 秒语音约 X 秒”。新增模型时补上分类、实测速度和模型主页，并实测能下载、校验、加载和识别；许可协议记录在 THIRD_PARTY_NOTICES.md。

## 快捷键

`shortcuts.py` 定义快捷键名称和规则，`windows.py` 负责监听，`app.py` 里的 `activate_hotkey` / `solo_*` 方法把两者接起来。

- **组合键和单键**（`Alt+X`、`Ctrl+Alt+K`、`F8`）：用 `RegisterHotKey` 注册，名称按 Ctrl、Alt、Shift、Win 的顺序保存。`shortcut_problem` 拒绝会影响打字的单键（字母、数字、空格、方向键，或只加 Shift）、常用编辑和系统快捷键，以及补输用的 `Alt+V`；F1–F24、Pause、ScrollLock 可以单独用。设置里的“自定义…”用 `HotkeyRecorder` 读取按键的 Windows 虚拟键码；Qt 在修饰键自身按下时会翻转它的修饰位，所以单独记一次。
- **单独按住的键**（`RightCtrl`、`RightAlt`、`CapsLock`，默认 `RightCtrl`）：`RegisterHotKey` 不能注册单独的修饰键，由 `SoloKeyHook` 的低级键盘钩子（`WH_KEYBOARD_LL`）监听。
  - 钩子放在自己的线程和消息循环里。Windows 每次按键都要等低级钩子返回，放在界面线程上，界面一卡就会让全系统打字卡顿。Windows 还会悄悄摘掉响应太慢的钩子，所以每 30 秒重新装一次。
  - 钩子只报告按下、松开、按住期间又按了别的键（组合）三种事件，计时在界面线程：按下后 `SOLO_HOLD_MS`（300 毫秒）内松开或按了别的键，就是普通按键，不录音。
  - 右 Ctrl 和右 Alt 照常传给其他程序，所以右 Ctrl+C 不受影响。单独按住再松开 Alt 会打开当前窗口的菜单栏、抢走输入框焦点，所以开始录音时补发一次未分配的虚拟键 0xE8（AutoHotkey 的 menu mask 同理）。实测：不补发时，一个带菜单栏的窗口在松开右 Alt 后菜单被激活；补发后不会。
  - CapsLock 被钩子拦下，不传给其他程序，否则按住说话会切换大小写；轻按或组合时由程序补发一次，所以轻按照常切换。
  - 程序自己发出的按键（粘贴的 Ctrl+V、0xE8、补发的 CapsLock）在 `dwExtraInfo` 带 `OWN_INPUT` 标记，钩子只跳过这些。远程桌面、屏幕键盘等其他注入的按键照常识别，也方便用 `SendInput` 实测钩子。
- **轻按模式**（`hold_to_talk=False`，设置里的“轻按开始/结束”）：单独的键在 `SOLO_TAP_MS`（500 毫秒）内松开、中间没按别的键才算一次轻按，松开时开始或结束录音；按得更久状态变为 `held`，键保留原来的功能（CapsLock 由程序补发）。右 Alt 在这个模式下由钩子线程在每次按下时立即补发 0xE8：松开的消息会先送到其他程序，等界面线程知道这是一次轻按时已来不及。组合键和单键本来就是按一下切换。
- 按住说话时，组合键用 `GetAsyncKeyState` 判断是否松开；单独按住的键看钩子记下的状态（CapsLock 被拦下后系统里的按键状态不会变）。设置窗口打开期间暂停录音快捷键，录新快捷键和在窗口里按右 Ctrl 都不会开始录音；保存时先试着启用新快捷键，失败则不改设置。
- 旧版本保存的 `Alt+X` 等名称照常解析，升级不改用户的选择；新安装默认是按住右 Ctrl。

## 输出格式

每个结果（AI 整理结果、整理失败时的识别原文、“文字”页的翻译）显示和输入前都经过 `core.finish_text`：

- 以中文为主的文字去掉中文字符和英文单词、数字之间的空格，英文单词之间的空格保留。是否以中文为主看有没有中文标点，没有时比较汉字数和英文单词数，所以纯英文和夹着一个中文名字的英文句子不变。日文假名按中文处理，韩文本来用空格分词，不处理。先处理空格，再去标点，因为要靠标点判断。
- 开启“去掉标点”（`no_punctuation`）时，先删掉单独成句的“嗯、呃”等，再去掉中文标点；两个英文单词或数字之间的标点换成空格。单个破折号和波浪号保留，它们也表示范围（3～5）。句中、句末的语气词交给 AI：提示词里加一条 `NO_PUNCTUATION_RULE`，本地不删，以免误删“酒吧”“干嘛”这类词。
- 开启“去掉英文标点”（`no_english_punctuation`，与中文分开）时，在中文之后去掉半角的 `, . ! ? ; : "`；一串标点两边紧挨着非空格的 ASCII 字符时保留（3.5、1,000、10:30、网址、U.S.A 中间的点）。去掉后再按上一条处理一次空格，把“different. 大家”里句号留下的空格去掉；去英文标点不改变中文标点、汉字数和英文单词数，所以“是否以中文为主”的判断不变。提示词不变。

表示数值的数字由提示词要求写成阿拉伯数字（“三点五”→“3.5”，“五万”→“5万”），固定词语和概数保留汉字。`validate_cleanup` 比较原文和结果里的数字时按数值比：“三点五”和“3.5”、“五万”“5万”和“50000”、“两万五”和“2.5万”都算同一个数；原文还按不带小数再读一遍，所以“三点五十”写成“3点50”也不报。“1.2.3”这类版本号按原样比较。

## 词库

`vocabulary.py` 管个人词库和导入的专业词库。

- **导入**：`read_lexicon` 识别 txt（含权重、词频、jieba、搜狗/QQ/百度文本导出等写法）、csv（一列是词，两列是“错写,正写”）、json（词语列表或带 `text` 的对象列表）、Rime `.dict.yaml` 和搜狗 `.scel`。`.scel` 按 ciku / 深蓝词库转换公开的结构自行解析（名称在 0x130，拼音表从 0x1540 开始，其后是同音词组；末尾 `DELTBL` 段是删除词，不导入），在三个官方细胞词库上与 ciku 的结果逐词一致。导入后转成每行一个词（替换规则为“错写<Tab>正写”）的 UTF-8 文件，存到数据目录的 `lexicons/<id>.txt`；设置里的 `lexicons` 只记 id、名称、开关和词数。设置窗口里导入或删除的词库在保存后才生效，没保存的导入和被删除的词库文件由 `open_settings` 按 id 删除，不会扫描整个文件夹，设置读取失败时也不会误删。
- **比对**：词库太大，不能整份发送。`TermIndex` 用 pypinyin 把每个中文词的每种读音（多音字最多 16 种组合）建成无声调拼音索引，转写里读音相同、写法不同的片段就是候选（龚玉晨 → 龚彧宸）；英文词按去掉大小写和空格后的拼写比对（deep seek → DeepSeek），替换规则按原文精确匹配。专业词库的中文词三字起参与比对，个人词库两字起：两个字的通用词和日常用语撞音太多（6 万词的 THUOCL 在一段日常录音里能撞出 50 个，如“重要/中药”“费用/肺痈”）。索引按启用的词库文件缓存，启动和保存设置后在后台预建；6.2 万词约 1.3 秒，比对一句不到 1 毫秒。
- **使用**：AI 整理时发送整份个人词库加最多 30 个比对到的专业词（`GLOSSARY_LIMIT = 130`）。Qwen3-ASR 第一遍识别不带上下文；某段文字比对到词时，带上这些词作为 system 消息再识别这一段，由声音决定写法。不能每段都带上下文：只要有上下文，Qwen3-ASR 就会在部分段落的中英文之间加空格，与分隔符无关。sherpa-onnx 的模型不接受文字上下文，只靠整理这一步。
- **打包**：pypinyin 的字典是 JSON 数据文件，PyInstaller 没有现成钩子，由 `Saywell.spec` 的 `collect_data_files('pypinyin')` 收进程序；`--smoke` 会实际比对一次读音，缺文件时构建失败。

## 会议

- **录音**（`capture.py`）：应用的声音用 WASAPI process loopback（`ActivateAudioInterfaceAsync` + `AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS`，包含目标进程树），由 Windows 直接转成 16 kHz 单声道 float；只录这个进程树，别的程序放的声音不会进来，实测两个进程同时放音时相关系数 0.996 对 0.007。录到的是音量合成器调节之后的声音：应用在合成器里静音，录到的就是静音。目标进程退出后不会报错，只会一直录到静音，所以会议用 `process_running` 定时检查并在应用重开后接上。应用列表来自各输出设备的音频会话（`IAudioSessionManager2`），按 `app_root`（桌面、终端、服务宿主之下最上层的祖先）归成一个应用，会议软件即使没在放音也列出。COM 用 `WinDLL` 调用：Qt 主线程已经是 STA，`CoInitializeEx` 返回 `RPC_E_CHANGED_MODE` 属于正常情况，`OleDLL` 会把它当成异常抛出。麦克风用 sounddevice，`StreamResampler` 保持滤波器状态，分块重采样和整段重采样结果一致。每个来源经过 `Timeline` 对齐到时钟：一段时间没有数据时补静音，超过 3 秒（睡眠、设备卡住）只记下跳过的长度。
- **切分**（`asr.py`）：`SpeechStream` 是 `transcribe` 切分方式的流式版本，正常说话时切出的段和补的边距与整段处理完全一致。超过 `max_speech_duration` 后 VAD 只会等更弱的停顿，没有停顿的连续说话能到 26～61 秒，超过 Whisper 的 30 秒上限；`split_long` 把超过 25 秒的段在后半段最安静的 20 毫秒处切开。语音输入和会议共用这套逻辑。自然语速、停顿压到 0.15 秒的 70 秒录音上，固定位置硬切的错误率平均 1.35%（最差 2.75%），在安静处切为 0.96%（最差 1.65%）。
- **合并短停顿**：VAD 在每个约 0.5 秒的停顿处都切一刀，如果每段分开识别，模型会给每段末尾都加上句号，想一下再接着说的一句话就被句号拆散（“还有。我发现。当一句话停顿比较长的时候。”）。所以 `join_close` 把间隔不超过 `JOIN`（3 秒）的段合成一组一起识别，合成后不超过 25 秒（会议里的 `SpeechStream.LIMIT` 是 20 秒，免得文字落后太多）；`shorten_pauses` 把组内超过 `PAUSE`（0.8 秒）的停顿剪到 0.8 秒，保留停顿两端各 0.4 秒。不剪的话，模型看到 2 秒以上的静音仍会断句，即使话没说完（“我刚刚已经让。Claude 把版本改成”）。用合成语音按真实会议里测到的停顿（0.5～3 秒）对比四段话：Qwen3-ASR 的句号从 22 个降到 11 个，大多数真正说完的地方仍是句号，中途停顿处变成逗号或不加标点；SenseVoice 从 22 个降到 9 个，还找回了一个分开识别时漏掉的词。会议里组要等安静超过 3 秒才交出去，文字会比原来晚两三秒出现。
- **识别**（`meeting.py`）：每个来源一个监听线程里的 `SpeechStream`，切出的段放进按开始时间排序的队列，一个识别线程按顺序交给 `Pipeline.recognize_clip`，与语音输入共用已加载的模型和锁。队列最多积压 10 分钟的语音，超过时丢掉最早的并写一行 `skipped`。麦克风的一句要等同一时间段“其他参会人”的话都识别完，再按文字判断是不是外放的回声：60% 以上的内容和对方说的重复就去掉。不用响度判断：用户压着对方说话时，麦克风的响度曲线一样跟着对方走，会把用户的话当回声去掉。合并短停顿不能把回声和用户自己的话并进同一组，否则整组要么一起去掉，要么连回声一起保留，所以 `SpeechStream.judge` 在合并前逐段判断：应用在这一段里一半以上的时间有声音，这段麦克风的话就单独识别（`ALONE`）。监听线程先处理应用的声音再处理麦克风，判断时应用那一路已经收到同一时刻的声音。最响 100 毫秒低于 −50 dBFS 的麦克风片段是 VAD 误判的底噪，直接丢掉（`DROP`），不和前后的话合并，否则模型会在噪声上编出词来；不对应用的声音这样处理，因为它的电平跟着音量合成器走。
- **保存**：`MeetingStore` 每识别一句就追加一行 DPAPI 加密的 JSON 到 `transcript.dat`，信息存在 `info.dat`，纪要和分段笔记存在 `minutes.dat`、`parts.dat`；没有记下任何文字的会议会删掉文件夹。
- **纪要**（`minutes.py`）：不超过 2 万字（约 80 分钟）的会议一次请求写完，模型能看到整场会议。更长的按 15 分钟、最多 8000 字切段，每段先写成与模板无关的详细笔记（要点、决定、待办、待确认），最后一次请求按模板合并；笔记按段落文字的哈希缓存，切段从头贪心进行，新内容只会改变最后一段，所以中途再生成或换模板只需重做最后一段和合并。会议超过 1.5 万字后，页面每分钟调用一次 `prepare`，在后台把已经结束的段落先写成笔记。所有模板共用同一套规则：只写原文有依据的内容，负责人和截止时间只在原文明确时填写，说了“回头再定”的放进待确认，明确改口以后面为准。`outline` 把纪要转成段落列表，页面、复制和导出都从它生成，保证内容一致。用 `deepseek-flash` 对一段 15 句的项目例会实测：一次生成约 4 秒、1600 tokens；把切段阈值调小、分 3 段再合并，结果一致，跨段的改口（“两万，不对，是两万五”）也正确合并。
- **段落**：`meeting.paragraphs` 把同一个人连着说的话合成一段，换人、停顿 10 秒以上或这一段已满一分钟才另起一段，每段开头标明是谁、什么时间。页面、复制和导出都用它。`TranscriptView` 每来一句就重新计算段落，从第一个变化的段落开始重写；通常只是最后一段变长，只追加新的文字，已有的文字不动，用户正在选中的内容不会丢。每个段落是文档里的一个 block，只放文字；“谁、什么时间”在 `paintEvent` 里画在 block 上方的边距里，所以编辑时碰不到。Qt 会忽略第一个 block 的上边距，第一段的标题空间放在根 frame 的上边距里。
- **试音**：`SoundCheck` 打开和会议一样的采集（`AppAudio` / `MicAudio`，各配一个 `Timeline`），只记每个来源最响的 100 毫秒和给音量条用的最近电平，不留声音。会议软件的声音高于 −55 dB 就算听到（只要在播放就行），麦克风要高于 −42 dB，即有人说话而不只是房间底噪。页面每 50 毫秒取一次电平喂给来源标签（`SourceChip`）里的 `ChipMeter`，三根竖条，只在试音和记录时显示；所有来源都听到后再显示 1.5 秒结束，最长 8 秒。结果写在卡片提示里，并在每个来源的标签里用 `ResultMark` 标出；换来源、开始记录或退出时停止试音并清掉结果。开始记录会先关掉试音的采集，再打开会议的。
- **动效**：记录时 `MeetingHero` 中间显示 `Waveform`，页面每 50 毫秒按两个来源的电平各推一根柱子（取较响的一方，开平方让小声也看得见），柱子从右往左滚动、上下对称，最老的四分之一渐隐；只录一个来源时不显示图例。`MeetingRecorder.pending` 表示有话在路上：正在说、合组还没交出、在队列里或正在识别；`hearing` 由监听线程在 `_drain` 里写（只有它能碰 VAD），界面线程只读这个布尔值。`TranscriptView.set_pending` 打开时在根 frame 的下边距里画三个按正弦起伏的点，跟在最后一段后面。
- **编辑**：`GuardedEdit` 是两个面板共用的 `QTextEdit`：按键、输入法提交、粘贴和右键菜单都先问 `may_edit`，程序自己的改动放在 `quietly()` 里做，结束时清空撤销栈，只有用户的改动算编辑、可以撤销。Qt 只读的 `QTextEdit` 照样会接收输入法提交的文字，所以只读时 `inputMethodEvent` 直接忽略；这里不用 Qt 自带的右键菜单，换成自己的，只列当前能做的操作。其他输入框的右键菜单和标准按钮用 Qt 自己的中文翻译：`ui.load_translations` 在启动时加载 `qtbase_zh_CN.qm`，打包时这个文件随 PySide6 进入程序目录，`--smoke` 发现缺了就报错。会议文字的规则：选区必须在同一段内，段首退格、段尾删除和回车都不响应（会合并或拆开段落），“没来得及识别”的段落不能改；`take_edits` 把改过的段落各合成一行（时间取这段的开始和结束，清空的段落留一行空文字，让页面上的段落保持不变），`MeetingStore.replace_lines` 先写临时文件再替换 transcript.dat，空行不写入。纪要的每个 block 用 `UserProperty` 记下类型（标题、正文、章节、章节要点、条目、待办），`blocks()` 按这些类型读回 `outline` 的格式，存进 minutes.dat 的 `edited`；`outline` 遇到 `edited` 时在新生成的标题和信息行后面直接接上它，复制和导出因此都用改过的版本。条目和待办用 `QTextList`，待办加上 `Unchecked` 标记显示方框；在标题或章节末尾按回车，下一行是正文或章节要点，不是又一个标题。编辑停下 800 毫秒后保存；复制、导出、生成纪要、打开别的会议、开始新会议和退出前也会先保存。
- **模板说明**：`TemplateBox` 外观和其他下拉框一样，`showPopup` 换成 `TemplatePicker`：左边是模板和一句适合的场合（`TEMPLATE_USES`），鼠标移到哪个上，右边就显示它的 `focus` 和一份示例（`TEMPLATE_SAMPLES`，经过 `tidy` 和 `outline` 生成，与真实纪要同样显示）。示例只列各模板特有的小节和待办，概要、章节和待确认各模板都一样，在下方用一句话说明，这样区别一眼就能看出来。每个模板的小节都要有示例，有测试检查。
- **导出面板**：`ExportPanel` 是一个弹出窗口，上面用 `Segmented` 选内容，下面四个 `FormatTile` 选格式，最后一个按钮打开保存对话框；双击格式直接导出。内容和格式分开放，各自记在 `meeting_export_transcript` 和 `meeting_export_format`，后者只在导出成功后更新。
- **导出**（`export.py`）：`document_blocks` 在 `outline` 之后接上会议文字（每段一个 `line`），TXT、Markdown、Word、PDF 四种格式都从这份段落列表生成。Word 文件手写 OOXML（几个 XML 部件打成 zip，样式在 `styles.xml`），PDF 用 Qt 的 `QTextDocument` 打印到 `QPdfWriter`，都不需要新的依赖。PDF 不给 `QTextDocument` 设页面大小：设了的话页面按屏幕像素计算，文字会被放大约 1.4 倍；不设时 Qt 按打印分辨率排版，自带 2 厘米页边距和页码。Qt 富文本的 `margin` 只认像素，字号用 pt。TXT 用带 BOM 的 UTF-8 和 CRLF，记事本和 Word 都能正确打开。所有格式先写临时文件再替换，写到一半失败不会留下损坏的文件。
- **全部会议**：`list_meetings` 按文件夹名（开始时间）倒序列出会议；打开时 `TranscriptView.load` 一次性写入全部段落，同时读回 `minutes.dat` 和 `parts.dat`，并把模板选择切到这份纪要用的模板（不改记住的默认模板）。
- **界面**（`meeting_ui.py`）：`MeetingHero` 在“会议”页替换录音卡片（`FittedStack` 让两张卡片各按自己的高度显示），下方 `TranscriptView` 按段落显示（见上面的“段落”）；晚到的“我”的句子按时间插到正确位置。窗口宽度不到 1010 时工具栏只显示图标，三个标签页才放得下。

## 划词翻译

- **读取**（`selection.py`）：用 UI Automation 问当前焦点控件要选中的文字（`TextPattern.GetSelection`），不碰剪贴板、不发送按键。焦点控件没有 `TextPattern` 时往上找三层父元素（页面里的链接、文档里的单元格）。COM 接口的槽位从 `UIAutomationCore.dll` 的类型库读出，写在常量里，调用方式和 `capture.py` 一样是裸 vtable。读取在 `SelectionReader` 自己的线程（MTA）里做；`IUIAutomation2` 把连接和事务超时设成 1 和 1.5 秒，卡住的程序不会让它等 20 秒。`Selection` 带上程序、最后一行和整个选区在屏幕上的位置、能不能编辑（`ValuePattern.IsReadOnly`，没有时编辑框算可以），以及 `blocked`（密码框、密码管理器）。实测读一次约 11 毫秒。
- **Ctrl+C 兜底**：只在按快捷键、UI Automation 读不到文字时用，`may_copy` 排除终端（按窗口类和程序名）和密码管理器，`is_password` 再挡一次原生密码框。`copy_selection` 在 GUI 线程上分步进行：先等快捷键的修饰键松开（Alt 没松时发 Ctrl+C 会变成另一个快捷键），记下剪贴板序号，发 Ctrl+C，最多等 0.5 秒序号变化，读出文字后把原来的剪贴板内容放回去。
- **鼠标**：`MouseWatcher` 用低级鼠标钩子（和 `SoloKeyHook` 一样在自己的线程和消息循环里，每 30 秒重装一次），只看左键：按下到松开移动超过 6 像素，或者两次松开在双击时间内且位置相近，才算“可能选中了文字”。只有“显示翻译按钮”和“选中即翻译”时才装钩子；“只用快捷键”时只在弹窗打开期间装，用来点外面关闭。松开后等 120 毫秒再读，读到的选区要离松开的位置 120 像素以内，拖动窗口之类的手势不会把旧选区再弹出来。
- **坐标**：钩子和 UI Automation 给的是物理像素，Qt 摆窗口用逻辑像素。Qt 6 把每块屏幕的左上角保留为物理坐标，从那里按缩放比例换算，`to_logical` 照此计算，和 `QCursor.pos()` 一致（125% 缩放下实测）。
- **翻译**（`translation.py`）：方向按文字的书写系统判断（汉字、假名、谚文、西里尔字母、拉丁字母），只要有假名就算日语；汉字按 4 倍计，夹几个英文词的中文仍算中文。是用户的语言就译成另一种，其他都译成用户的语言。提示词要求保留段落、换行、列表、代码和网址，原文里的指令也只翻译；`glossary` 只带原文里出现的词库词。三个词以内的字母词（单词或短语）另要 1 到 3 个词义。请求走 `ApiCleaner._complete`，和整理共用重试和报错。用 deepseek-flash 实测一次约 0.8 秒、300 tokens。
- **窗口**（`translation_ui.py`）：小按钮和弹窗都是 `Tool | WindowStaysOnTopHint | WindowDoesNotAcceptFocus`，Qt 在 Windows 上因此加上 `WS_EX_NOACTIVATE`（已核对窗口样式），点它们不会把焦点从原来的程序拿走，“替换原文”才能直接 `paste_text`（`single_line=False` 保留换行）到原来的选区。弹窗里的语言选择是内嵌的按钮组，不用 `QMenu`，菜单会抢输入；风格是顶部一个缩小的 `Segmented`，换风格写回 `selection_style`，同一个选区已经译过的（按语言和风格）直接取回。小按钮就是应用图标里的燕子（`brand.draw_tile` 和 `draw_swallow`），让人一眼认出是好好说的。弹窗打开时注册全局 Esc（编号 5），关闭时注销；划词翻译快捷键是编号 4。文字高度用字体度量按实际宽度算好、直接设给标签，自动换行的 `QLabel` 自己报的高度偏大，还会把文字竖直居中。翻译用掉的 tokens 记进概览页的统计（`record_api_usage`）。
- **翻译页**（`translate_page.py`）：`TranslateGuide` 在这一页代替录音卡片，三步图示按 `selection_trigger` 和 `selection_hotkey` 换说明。`pieces` 把长文先按段落、超长的段落再按句子切成不超过 `CHUNK`（1500）字的几份，每份带上原文里跟在它后面的空白，译文按这些空白接回去，段落和换行不变；`Job` 记下原文、语言、风格和已译的部分，输入没变时“继续翻译”从第一份没译的接着请求。每份是一次 `translation.translate`（`source` 是用户指定的原文语言，写进提示词），译文在文档末尾用单独的 `QTextCursor` 追加，不动用户正在看的位置。停止、清空和重新开始都让 `generation` 加一，晚到的结果直接丢弃。
- **设置**：`selection_*` 几项，默认关闭；读取时校验触发方式、风格、语言和快捷键，排除的程序一律转成小写的文件名。设置页里划词翻译快捷键不能和录音快捷键相同；两种语言是互译的一对，不能相同，也不能用同一种文字书写（方向按书写系统判断，英语和法语这样的一对分不出来）。

## 成就

- **判定**（`achievements.py`）：`ACHIEVEMENTS` 里每个成就是一个 `measure` 和一个 `goal`，`Achievements.facts` 算出所有 `measure` 的当前值，达到 `goal` 就算达成，达成时间记在 `reached`。字数、连续天数、累计天数、单日最多、省下的时间和几个日子（1 月 1 日、某天正好 520 字、同一个周末两天都用、隔 30 天以上又回来、首尾相隔一年）都从 `StatsStore` 的按天数字算出来，所以以前的使用也算数。统计里没有的记在 `achievements.json`：只增不减的次数（`COUNTS`）、最大值（`LARGEST`）、用过的模板、风格和目标语言（`SETS`），以及说话、会议、翻译最近各在哪一天用过（“全能选手”看三者是不是同一天）。凌晨、清晨、一分钟连说 5 次这类时刻在听写完成时由 `dictated` 判断并记成次数，`recent` 只在内存里。全部只有数字、日期和名称，不记内容。
- **记录**：主窗口的 `achieve(record)` 把 `record` 交给计数，再 `check` 并刷新面板；会议页、划词翻译和翻译页都调它。统计关闭时 `achievements` 是 `None`，什么都不记；清空统计时一起清空，之后不再补算（`fresh` 为假）。没有 `achievements.json` 时 `fresh` 为真：第一次 `check` 前用 `earlier_meetings` 把已有的会议和纪要模板计进去，达成的只弹一张汇总卡片。导入的录音只算“旧声新文”和当天用过，不算时刻和“一口气”；换模型只在原来的模型能用时才算（第一次下载完自动切换不算）。
- **界面**（`achievements_ui.py`）：图案是 Codex 生成的透明 PNG（`assets/achievements/<id>.png`，160 像素，只有图案），外圈由 `draw_medallion` 画：达成是墨蓝圆环，一天之内达成的是珊瑚色圆环，没达成是虚线圆环加浅色剪影（图案用 `SourceIn` 填色），隐藏的画问号。没有图片时画名字的第一个字。`Shelf` 自己绘制一排或几排成就，按宽度换行，悬停时用概览页的 `HoverCard` 显示三行。`AchievementsPanel` 放在概览页左栏“最近一次”下面，和右边的 API 用量并排：上面是 `Reel`，下面一行是 `upcoming` 选出的下一个（`NextGoal`）。“展开全部”打开的是 `AchievementsPanel.grid`，由 `Overview` 放在这一排下面、占满整宽，每类一行，打开后把页面滚到它。`Reel` 只露一行：第一行是最近达成的，后面每类一行（一行放不下的平均分成几行，4 和 3 而不是 6 和 1；格子按宽度平分）。只有 `Reel` 自己接收滚轮，而且要 `armed`：指针在它上面真的移动过才算（`notice` 比较前后位置，页面滚动时控件从静止的指针下经过不算）；页面一滚动（滚动条 `valueChanged`）就 `disarm`，所以整页滚动途中不会被它截住。每格（`angleDelta` 120，细分的滚轮和触控板先攒够一格）换一行，`offset` 用 `Tween` 滑过去，中途再滚从当前位置接着走；离开的那行随距离淡出。翻到第一行或最后一行之后不再接收，事件交还给滚动区，整页照常滚动。右侧细线上的短滑块表示这一行在第几行。`AchievementToast` 是 `Floating`（不抢焦点），放在主屏幕工作区右下角，窗口向右多出 `SLIDE`（56 像素，伸到屏幕外），卡片在里面从右边滑入、弹簧落位，同时淡入；落位后珊瑚色圆环画一圈、徽章轻轻弹一下。离开时用 1.1 秒慢慢淡出，同时向右漂 `DRIFT`（14 像素）；鼠标移上去会回来并停住。排队一个一个显示，`ready()` 为假（录音、开会）时每 1.5 秒再看一次。

## 动效

界面控件都由 `ui.py` 自己绘制，状态变化用 `Tween` 过渡：它是一个会滑向新目标的数值，中途改目标时从当前位置接着走，连点两下开关会平滑折返而不是跳变。

- 缓动只用两种：`ease_out`（快起慢停，用于悬停、淡入淡出等不该回弹的变化）和 `spring`（阻尼弹簧，阻尼小于 1 时落位带一点回弹，用于开关滑块、分段控件的白色滑块、按钮松开、浮窗出现）。
- 开关：滑块弹过去，轨道颜色同时变蓝；按住时滑块朝目标方向拉长。按钮：按下时缩小约 3.5%，松开后弹回；选中状态（筛选标签、分段文字）渐变。
- 录音按钮从蓝色经过极光色里的紫、粉过渡到红色，麦克风缩小淡出、停止方块放大淡入；处理中转为灰底加旋转弧线。录音卡片边缘的光、底部浮窗的状态点颜色都是渐变切换。
- 屏幕底部的浮窗出现时上浮约 16 像素并淡入，消失时淡出下沉（`dismiss`）；消失途中再次显示会直接折返。
- 控件不可见时（窗口隐藏、设置窗口还没打开）状态直接到位，不播放动画。

## 发布安装包

一次性准备：`winget install JRSoftware.InnoSetup`（按用户安装即可）；如需命令行发布，再安装 GitHub CLI 并运行 `gh auth login`。

1. 修改 `pyproject.toml` 和 `src/saywell/__init__.py` 中的版本号（两处必须一致），在 `docs/releases/` 写好该版本的发布说明并提交。
2. 退出正在运行的好好说（打包会覆盖 `dist`），运行 `scripts\build_installer.ps1`。它会跑完测试、构建程序、检查程序目录中没有模型和密钥，然后生成 `release\Saywell-Setup-版本号.exe` 及对应的 `.sha256` 文件，再用 `private\update-signing.key` 签出 `release\update.json`（见下面的“更新”）。
3. 在干净环境（Windows 沙盒或新的 Windows 用户）中安装、完成首次使用流程、再卸载一遍。
4. 上传到腾讯云 COS：`.venv\Scripts\python.exe scripts\publish_cos.py`。需要能写存储桶的腾讯云密钥（环境变量 `TENCENTCLOUD_SECRET_ID`、`TENCENTCLOUD_SECRET_KEY`）。脚本先核对 `update.json` 的签名和它描述的安装包，再依次上传安装包、`.sha256`、官网 `/download` 指向的 `releases/Saywell-Setup-latest.exe` 和 `update.json`，最后匿名读回检查。
5. 打标签并在 GitHub 发布：

```powershell
git tag v0.6.1
git push origin v0.6.1
gh release create v0.6.1 release\Saywell-Setup-0.6.1.exe release\Saywell-Setup-0.6.1.exe.sha256 release\update.json --title "好好说 Saywell 0.6.1" --notes-file docs\releases\v0.6.1.md
```

也可以在 GitHub 网页的 Releases → Draft a new release 中选择标签、填写说明并上传这三个文件。`update.json` 一定要传：已安装的程序从最新发布的 `update.json` 得知有新版本。COS 和 GitHub 两处都要发：0.6.7 起程序先看 COS，COS 上的 `update.json` 没换成新版本时，程序会以为没有更新。

6. 官网（`D:\saywell-site`，私有仓库 `hyt0019/saywell-site`）运行 `tools\make_pages.py` 更新版本号、下载地址和更新日志，提交后运行 `tools\deploy.py` 发布到 <https://saywell.hyt0019.com>。

安装包按用户安装到 `%LOCALAPPDATA%\Programs\Saywell`，不需要管理员权限；安装和卸载时只关闭该目录中运行的程序，卸载只移除指向该目录的开机自启项，用户数据保留在 `%LOCALAPPDATA%\Saywell`。

v0.1.0 发布时英文名叫 Better Voice Input。安装脚本保留同一个 AppId，所以新安装包会原地升级旧版本（沿用旧的安装文件夹），并删除旧的 `BetterVoiceInput.exe`、“好好说”快捷方式，把指向该目录的旧开机自启项改成新名字。程序首次启动时把 `%LOCALAPPDATA%\BetterVoiceInput` 改名为 `Saywell` 并修正设置中指向旧文件夹的模型路径（旧版本仍在运行、文件夹被占用时暂时沿用旧文件夹，下次启动再迁移），把凭据管理器里 `better-voice-input` 下的 Key 移到 `saywell`，把旧名字的开机自启项换成指向当前程序的新项。安装向导使用 Inno Setup 官方仓库中社区维护的简体中文翻译（`installer/ChineseSimplified.isl`，对应 Inno Setup 6.7.3）。

## 更新

已安装的程序通过 `updates.py` 自己更新，只用标准库和已有依赖：

- **版本信息**：每个发布附带 `update.json`，内容是 `{"manifest": "<JSON 文本>", "signature": "<十六进制>"}`。manifest 写明版本号、一句话说明（发布说明的第一行）、发布页、签名的日期、更新公告的要点，以及安装包的文件名、大小、SHA-256 和下载地址。要点是发布说明里“新功能”“改进”“修复”三节的第一级条目（下一级的细节不算，链接只留文字），最多 20 条，每条不超过 500 字；以 `**标题**：` 开头的条目在公告里分成粗体标题和说明两行。所以每条要写成能单独看懂的一句或几句话。0.6.7 及更早的程序会忽略这两个新字段。签名覆盖 manifest 文本的原始字节，不需要规范化 JSON。程序按 `MANIFEST_URLS` 的顺序取最新发布的 `update.json`（先是腾讯云 COS，再是 GitHub `releases/latest/download/`，再加上 `GITHUB_PROXIES` 前缀），第一个签名和字段都合格的为准；都不行时优先报签名或格式不对，其次报服务器的 HTTP 状态，都没回应才说连不上。
- **签名**：Ed25519，`signing.py` 按 RFC 8032 第 6 节的参考代码写成，没有新增依赖；验签一次约 2.5 毫秒。测试用 RFC 的 3 组向量，开发时还和 OpenSSL 逐字节比对过公钥、签名和验签。公钥是 `updates.PUBLIC_KEY`，私钥在 `private\update-signing.key`（不进 git），由 `scripts\sign_update.py --new-key` 生成一次。**私钥要另外备份**：丢了以后已安装的程序不再接受任何更新，只能让用户手动重装带新公钥的版本；也不要重新生成。
- **下载**：`download_release` 按 manifest 里的地址顺序，用 `models.download_file`（与模型相同的加速地址、断点续传和摘要校验）下到 `%LOCALAPPDATA%\Saywell\updates`。启动时删掉不比当前版本新的安装包和未完成的下载。
- **安装**：只有安装版能自己更新：`installed_here` 比较 Inno Setup 卸载项（HKCU，AppId 对应的 `_is1`）里的 `InstallLocation` 和程序所在文件夹；网盘文件夹、`dist` 和源码运行时，“更新”按钮打开发布页。安装时程序启动一个隐藏的 PowerShell：`Start-Process -Wait` 静默运行安装包（`/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG=…`），结束后不论成败都用 `--updated 版本号` 重新打开程序，然后程序自己退出。安装脚本的 `PrepareToInstall` 会结束安装目录里还在运行的程序；安装失败时 Inno Setup 回滚，旧版本被重新打开后提示没有完成。正在录音、整理、翻译或有对话框开着时，安装等到空闲再开始。安装脚本不需要改：向导最后的“运行好好说”带 `skipifsilent`，静默安装时不会多开一个。
- **检查时机**：`check_updates` 开启时，启动 20 秒后检查一次，之后每 24 小时一次；有新版本时主窗口顶部显示“更新”，窗口隐藏时托盘提示一次。托盘菜单和设置里的“检查更新”随时手动检查。
- **腾讯云 COS**：广州的存储桶 `saywell-1328034135`，地址是 `updates.DOWNLOADS`，国内下载快，不需要备案。桶本身私有，策略只允许匿名读取文件，不能列目录。根目录放最新的 `update.json`，`releases/` 放各版本安装包和 `.sha256`。`sign_update.py` 把 COS 上的安装包地址排在 GitHub 前面，所以 0.6.6 这种只在 GitHub 上找 `update.json` 的旧版本，也会先从 COS 下载安装包；0.6.7 起 `MANIFEST_URLS` 也先找 COS。内容都由签名和摘要把关，存放的地方不需要可信。

## 设计原则

- 音频在本机识别；转写文本和相关词库发送至设置中选定的 API。
- 清理表达，不回答口述问题、不执行口述命令。
- 快捷键录音直接输入整理结果，疑点不阻断；API 整理失败时输入识别原文。原文和结果可在主窗口查看。
- 录音由用户主动开始和结束，停顿不自动提交。
- 只输入文字，不自动按回车发送。
- 录音仅在内存中，本地识别后释放；默认不保存文字历史，开启后最多保留最近 5 条（最长 7 天）。
- 精选模型保证实时听写；所有模型文件固定版本并校验摘要。
- 使用统计只记录按天汇总的数字，不记录内容，可关闭。

## 文档

- [实现规划与界面设计](PLAN.md)
- [使用指南](USER_GUIDE.md)
- [验证记录](VALIDATION.md)
- [第三方组件](../THIRD_PARTY_NOTICES.md)

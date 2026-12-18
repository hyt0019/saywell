@AGENTS.md

# 只对 Claude Code 有用的

- 会话开头附带的「提醒事项」汇总只是背景：用户没问起就不要在回复里提，结尾也不要带一句（用户 2026-11-13 要求，电脑到点会自己通知）。
- 沙箱里 pytest 默认的临时目录和 `.pytest_cache` 可能被拒绝访问，这时加 `-p no:cacheprovider --basetemp=<scratchpad>\pt`。

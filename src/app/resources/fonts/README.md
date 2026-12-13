# 字体资源

本目录存放打包内嵌字体。**仅允许使用 SIL Open Font License 字体**。

## 已下载字体清单

| 文件名 | 字体 | 字重 | 大小 | 协议 | 用途 |
|--------|------|------|------|------|------|
| `SourceHanSansSC-Regular.otf` | 思源黑体 SC (Source Han Sans SC) | Regular | ~15.8 MB | SIL OFL 1.1 | 中文 UI 主字体 |
| `SourceHanSansSC-Bold.otf` | 思源黑体 SC (Source Han Sans SC) | Bold | ~16.2 MB | SIL OFL 1.1 | 中文 UI 标题/强调 |
| `JetBrainsMono-Regular.ttf` | JetBrains Mono | Regular | ~264 KB | SIL OFL 1.1 | 等宽代码字体 |
| `JetBrainsMono-Bold.ttf` | JetBrains Mono | Bold | ~268 KB | SIL OFL 1.1 | 等宽代码强调 |

字体与 Quotor 项目 `src/quotor/resources/fonts` 完全一致：全局 QSS
（`resources/qss/theme.py` 的 `*` 规则）字体栈的第一位就是
`"Source Han Sans SC"`，必须随程序分发才能保证 Windows 上不落到
`Microsoft YaHei`——同一 13px 字号下雅黑字面比思源黑体大约 15%，
界面会整体显得粗大、不精致。

## 来源 URL

### 思源黑体 SC (Source Han Sans SC)

- 仓库: https://github.com/adobe-fonts/source-han-sans
- 分支: `release`
- 路径: `OTF/SimplifiedChinese/SourceHanSansSC-Regular.otf`、`OTF/SimplifiedChinese/SourceHanSansSC-Bold.otf`
- 直链:
  - https://github.com/adobe-fonts/source-han-sans/raw/release/OTF/SimplifiedChinese/SourceHanSansSC-Regular.otf
  - https://github.com/adobe-fonts/source-han-sans/raw/release/OTF/SimplifiedChinese/SourceHanSansSC-Bold.otf
- 协议: SIL Open Font License 1.1 (https://openfontlicense.org)

### JetBrains Mono

- 仓库: https://github.com/JetBrains/JetBrainsMono
- 官网: https://www.jetbrains.com/lp/mono/
- 版本: v2.304
- 路径: `fonts/ttf/JetBrainsMono-Regular.ttf`、`fonts/ttf/JetBrainsMono-Bold.ttf`
- 协议: SIL Open Font License 1.1

## 禁止使用

- 微软雅黑 (Microsoft YaHei) —— 微软版权
- 苹方 (PingFang SC) —— Apple 版权
- 华文系列 —— 商业版权

## 安装方法

字体文件直接放在本目录下，`app/main.py` 的 `_load_fonts()` 启动时用
`QFontDatabase.addApplicationFont()` 逐个加载；`section2.spec` 的
`datas=[("src\\app\\resources", "app\\resources")]` 会把整个 resources
目录打进安装包，无需额外配置。

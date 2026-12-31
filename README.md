<p align="center">
  <img src="assets/moku-icon.png" width="280" alt="MOKU">
</p>

<h1 align="center">MOKU</h1>
<p align="center"><strong>Pizza party~ It's coming coming soon~</strong></p>
<p align="center">集浏览、下载、收藏、榜单、账号管理为一体的工具。</p>

<p align="center">
  <a href="https://github.com/Xirti/Pixiv-Bulk-Image-Downloader/releases/latest"><img src="https://img.shields.io/github/v/release/Xirti/Pixiv-Bulk-Image-Downloader?label=Release" alt="最新版本"></a>
  <a href="https://github.com/Xirti/Pixiv-Bulk-Image-Downloader/releases"><img src="https://img.shields.io/github/downloads/Xirti/Pixiv-Bulk-Image-Downloader/total?label=Downloads" alt="累计下载量"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPL--3.0--only-2463ae" alt="GPL-3.0-only"></a>
  <img src="https://img.shields.io/badge/Windows-10%20%2F%2011%20x64-0078D4" alt="Windows 10 / 11 x64">
</p>

<p align="center">
  <strong><a href="https://github.com/Xirti/Pixiv-Bulk-Image-Downloader/releases/latest">📥 下载最新版</a></strong> ·
  <a href="docs/RELEASE_NOTES.md">更新日志</a> ·
  <a href="#faq">常见问题</a> ·
  <a href="https://github.com/Xirti/Pixiv-Bulk-Image-Downloader/issues">反馈问题</a>
</p>

> [!TIP]
> **v3.0.0 可以单独用网页版搜动图了。** 平时用 App 授权，偶尔想按类型找动图、漫画或插画？在「设置 → 账号与通知 → 作品搜索」里打开开关，点「保存设置」。[第一次使用，先看这里](#web-search)。

## 📦 安装与更新

在 [Releases](https://github.com/Xirti/Pixiv-Bulk-Image-Downloader/releases/latest) 展开 **Assets**，任选其一下载。

| 类型 | 使用 |
| --- | --- |
| **安装版**　`MOKU-Setup-v3.0.1-windows-x64.exe` | 第一次用推荐选这个。按提示安装，从开始菜单打开 MOKU。 |
| **便携版**　`MOKU-v3.0.1-windows-x64.zip` | 完整解压，打开 `MOKU` 文件夹，双击 `MOKU.exe`。移动时请带上整个文件夹。 |

- 需要 Windows 10 或 11 的 64 位系统、[Microsoft Edge WebView2 运行时](https://developer.microsoft.com/microsoft-edge/webview2/) 和能访问 Pixiv 的网络。两个版本都已包含 Python。
- 已经在用 MOKU？打开「我的账号 → 设置 → 关于与更新」，点「检查更新」。安装版和便携版共用当前 Windows 用户的配置与下载历史。
- `MOKU-update` 开头的文件供程序检查更新时使用。GitHub 自动生成的 `Source code` 是源码。

## ⚠️ 使用声明

**MOKU 免费提供。我们希望它一直能被免费分享。** 如果你觉得好用，欢迎将仓库链接分享给好友。但我们不希望有人原样照搬本就免费开源的项目，并以此牟利，包括但不限于：收费分发、捆绑销售或做付费代下——还请各位正视这一点。

从 v3.0.0 起，MOKU 采用 [GNU GPL 第 3 版（GPL-3.0-only）](LICENSE)。你可以使用、研究、修改和分享它。分发程序时，请按 GPL 提供对应源码并保留版权与许可声明。分发修改版还须标明改动及日期，并沿用 GPL。

**画师的作品另有授权。** 用户通过本项目下载作品，并没有获得作品相应的转载、售卖或商用的许可。还请尊重画师的意愿。

MOKU 由 Xirti 独立开发，与 pixiv、SauceNAO 均无官方隶属关系。使用时请遵守平台规则，妥善保管账号信息。[完整声明](docs/USAGE.md) · [隐私说明](docs/PRIVACY.md)

## 🚀 快速开始

1. 打开「我的账号 → 资料」，选择「App 授权（推荐）」或「网页登录（兼容）」，跟着提示完成登录。
2. 回到首页，输入 `你想搜索的tag`，点「开始寻找」。想随便逛逛，也可以去「发现」查看当天的榜单。
3. 单击作品预览，双击看详情。一组图有十张，例如只想留第 2 张和第 7 张，请在详情里勾选这两张。
4. 之后可以继续逛其他页面。挑好后打开「采集篮」，确认保存位置、画质和格式，再一起下载。

<p align="center">
  <img src="assets/readme/home-light.png" width="1180" alt="在 MOKU 首页按标签搜索初音未来的动图">
</p>

### 收藏和采集篮

点 **❤**，作品会收藏到你的 Pixiv 账号，可以选公开或私密，也可以编辑收藏标签。点画师名旁的 **＋**，就能在关注新作里看到对方的新作品。

勾选左上角的方框，图片会放进本机的**采集篮**。批量下载完成后，默认移除已下载的图片。想保留全部勾选，可以到「设置 → 下载」关闭自动清空。

## 🔍 找作品

| 已知信息 | 检索办法 |
| --- | --- |
| 一个标签 | 输入 `猫` |
| 几个标签 | 输入 `猫;初音ミク`，匹配同时带有这些标签的作品 |
| 作品 ID | 输入 `pid:123456`，或选「作品 ID」后直接填数字 |
| 画师 ID 或名字 | 输入 `uid:123456` 或 `author:画师名`，遇同名画师则从列表里选 |
| 不知道出处的图片 | 点「以图找图」，选择、粘贴或拖入图片。确认上传后由 SauceNAO 查询来源 |

标签最多填 6 个，中英文分号都能分隔。可以筛选作品类型、AI 生成作品、内容范围和发布时间，日期按日本时间计算。按收藏数排序时，标签搜索最多比较 500 件作品。

<a id="web-search"></a>
### 用网页版搜索动图、漫画和插画

**一直用网页登录**的用户无需额外设置。**平时用 App 授权**的用户按下面三步操作。

1. 在「我的账号 → 资料」中切换到「网页登录（兼容）」，用同一个 Pixiv 账号登录。
2. 切回「App 授权（推荐）」，打开「设置 → 账号与通知 → 作品搜索」。
3. 打开「用网页版搜索动图、漫画和插画」，点「保存设置」。账号核对成功后生效。

以后按默认顺序搜标签，选了这三类作品中的一种，就会用网页版方案查找。「所有作品类型」、按收藏数排序、找画师、看详情和下载仍用 App方案。

| 账号与通知 | 以图找图 |
| --- | --- |
| <img src="assets/readme/settings-dark.png" alt="夜间主题下的作品搜索与 Pixiv 显示设置" width="620"> | <img src="assets/readme/source-search.png" alt="在以图找图页面选择图片或输入 Pixiv 链接" width="620"> |

## 🖼️ 浏览与下载

| 想做什么 | 操作方案 |
| --- | --- |
| 逛榜单、追新作 | 「发现」里有推荐、综合日榜、周榜、月榜、新人榜和原创榜。关注画师的新作可以单独查看。 |
| 查看大图 | 单击预览，双击查看详情。弹窗里用方向键翻图，按 Esc 关闭。「设置 → 图片预览」可选网格、原比例布局和敏感图片模糊。 |
| 整理下载文件 | 「设置 → 下载」可指定文件夹和文件命名规则。下载时可以跳过已有文件，暂停后可继续。 |
| 保存动图 | 可选 GIF、MP4 或 ZIP 帧包。只有转 MP4 需要额外安装支持 `libx264` 的 FFmpeg。 |
| 找之前下载的图 | 在下载历史里搜标题、画师或作品 ID，可直接打开文件所在的目录。 |

普通偏好改好后，记得点「保存设置」。请求模式、更新通道和每日检查更新会自动保存。Pixiv 浏览与显示设置会直接同步到官网。SauceNAO 的查询方式和 API Key 用「保存搜图设置」单独保存。

<a id="faq"></a>
## ❓ 常见问题

<details>
<summary><b>官网有这张图，为什么我这里搜不到？</b></summary>

先确认登录的是同一账号，再看作品类型、AI、日期和安全范围。需要查看年龄限制作品时，还要检查 Pixiv 账号的浏览权限。网页登录后可在「设置 → 账号与通知 → Pixiv 浏览与显示」查看。收藏列表还分公开和私密。

</details>

<details>
<summary><b>提示网页登录已失效，要退出整个账号吗？</b></summary>

不用。点「前往登录管理」，选「网页登录（兼容）」并重新登录。如果平时用 App 授权，登录后切回 App，再到「作品搜索」里开启并保存。遇到网络超时，先打开「使用说明 → 模式与网络 → 网络诊断」检查连接。

</details>

<details>
<summary><b>为什么选择不了 MP4？</b></summary>

请确认 FFmpeg 支持 `libx264`，把 `ffmpeg.exe` 所在的文件夹加入系统的 `PATH`，再重启 MOKU。只保存 GIF 或 ZIP 可以跳过这一步。

</details>

<details>
<summary><b>以图找图会上传我的图片吗？</b></summary>

确认查询后，MOKU 会把处理过的图片副本发给 SauceNAO。请勿上传含有隐私信息的图片。可以使用官网查询，也可以在「设置 → 以图找图」里填入自己的 API Key。

</details>

<details>
<summary><b>换了便携版，为什么还看得到原来的设置？</b></summary>

安装版和便携版都把本机数据保存在 `%LOCALAPPDATA%\MOKU`。卸载时默认保留，勾选清除个人数据会同时影响两个版本。已经下载的作品文件会保留。

</details>

## 🛠️ 从源码运行

<details>
<summary>开发环境、目录和 Windows 打包</summary>

准备 Windows x64、Python 3.12 和 WebView2，在 PowerShell 中执行。

```powershell
git clone https://github.com/Xirti/Pixiv-Bulk-Image-Downloader.git
cd Pixiv-Bulk-Image-Downloader
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.lock
python moku_app.py
```

从 [moku_app.py](moku_app.py) 启动桌面窗口。[web/](web/) 负责交互，[server.py](server.py) 处理本机请求。搜索、账号、下载等功能集中在 [moku/](moku/)。构建工具在 [packaging/](packaging/)，项目文档在 [docs/](docs/)。

构建开发版还需要 Node.js。生成安装程序时另需 Inno Setup 7。

```powershell
python -m pip install -r requirements-build.lock
.\packaging\make-release.ps1 -Development
.\packaging\build-installer.ps1 -Development -SkipBuild -Compiler 'C:\Program Files\Inno Setup 7\ISCC.exe'
```

生成的压缩包和安装程序位于 `release/`。正式版另需工程验收记录与发布签名，详见[发布说明](docs/RELEASE_SIGNING.md)。

</details>

## 💬 反馈与致谢

遇到问题，欢迎[提个 Issue](https://github.com/Xirti/Pixiv-Bulk-Image-Downloader/issues)。写上 MOKU 版本、Windows 版本、操作步骤和报错原文，作品相关问题可以附原站链接。截图时请注重个人隐私，不要裸奔。

感谢 [pywebview](https://github.com/r0x0r/pywebview)、[Pillow](https://github.com/python-pillow/Pillow)、[curl_cffi](https://github.com/lexiforest/curl_cffi) 和 [PyInstaller](https://github.com/pyinstaller/pyinstaller) 等项目的开发者，本项目参考了部分这些设计。也谢谢每一位愿意向我们反馈使用体验的用户们，你们的支持就是我最大的动力。

如果你喜欢画师的作品，记得去原站为他们点赞、留言和关注！🎉

**Xirti** · [GPL-3.0-only](LICENSE) · [项目归属](docs/NOTICE.md) · [第三方许可](docs/THIRD_PARTY_NOTICES.md) · [安全反馈](docs/SECURITY.md)

哦对了

今日新增任务&#126;🤓终末地工业即刻启动！😋<br />
本次生产目标是🤔——pizza！🥰<br />
pizza party &#126; 🤗it's coming coming soon &#126;😉<br />
build it up &#126; 👍fire it up &#126;👍<br />
taaaake a bite🤩<br />
pizza party &#126; 🤗from talos- to you &#126;😉<br />
one for me 😋<br />
and one for you😘<br />
pizza party &#126; 🤗it's coming coming soon &#126;😉<br />
cut it up &#126; 👍pick it up &#126;👍<br />
taaaake a bite😍<br />
pizza party &#126; 🤗it's coming coming soon &#126;😉<br />
one for me 😋<br />
and one for you😘<br />
自动生产&#126;💪自动切片&#126;🤜自动检测&#126;👀自动试吃&#126;👅<br />
自动生产&#126;💪自动切片&#126;🤜自动检测&#126;👀自动试吃&#126;👅<br />
生产继续&#126;❤️试吃继续&#126;❤️生产继续&#126;❤️试吃继续&#126;❤️<br />
原料充足&#126;😃设备正常&#126;😄肚子异常&#126;😱原因不详&#126;🤯

# X Vault

把公开的 X（Twitter）帖子、Thread、图片，以及 TikTok 公开视频保存到自己的空间。**个人自部署、单用户使用**，支持 iPhone 快捷指令分享收藏，以及可选的 Notion 同步。

- **iPhone 一键收藏**：从 X 分享到「收藏到 X Vault」，无需切换 Safari。收到「收藏完成」才表示 Notion 已写入；「正在处理」不代表完成。
- **图文、Thread 与 X Articles**：解析正文与可获取的媒体；X Articles 长文优先提取标题和完整正文（包括常见标题、列表、引用和文章配图链接），写入 Notion。第三方接口无法返回文章正文时会报告归档不完整，不把原文链接冒充全文；Thread 也不保证抓取完整。
- **视频**：新版「视频存相册」快捷指令识别到 MP4 视频后自动存入 iPhone「照片」，ZIP/WebM 等文件仍回退保存到「文件」；X 图文继续存 Notion。旧版快捷指令依然可用。
- **TikTok 公开视频**：网页粘贴常规链接或 vm/vt 短链，解析后下载 MP4 等视频到设备；新版「视频存本机」iPhone 快捷指令也支持从 TikTok 分享后本地下载，不写入 Notion。不支持私密内容、图集或直播。
- **网页连接 Notion**：填入一次内部连接密钥和收藏页面链接，后续快捷指令不用改。

## 1. 部署 X Vault

推荐使用 [Render](https://render.com/) Docker Web Service：

1. Fork 本项目，在 Render 新建 **Blueprint**，连接仓库的 `render.yaml`；也可以手动创建 Docker Web Service。
2. Render → Environment 设置 `APP_TOKEN`（至少 24 位随机字符）。Blueprint 若已生成，可沿用它。其他 Notion 变量可以先不填。
3. 部署后访问 `https://你的服务名.onrender.com/health`，确认返回 `"ok": true`；再打开服务首页，输入 `APP_TOKEN`。此健康检查也支持 UptimeRobot 免费版默认的 HEAD 请求。

详细步骤见 [Render 部署说明](RENDER-DEPLOY.md)。

## 2. 连接自己的 Notion

无需注册公共 OAuth 应用，也不需要 Client ID、Client Secret、回调地址。

1. 在 [Notion 我的集成](https://www.notion.so/profile/integrations) 创建**内部连接**，打开读取、插入、更新内容权限，并复制密钥。
2. 在 Notion 新建普通页面（例如「X 收藏」），在页面的「··· → 添加连接」中授权刚创建的连接访问该页，然后复制该页面链接。
3. 回到 **X Vault 首页 → 连接 Notion**，粘贴连接密钥和页面链接，点击 **验证并保存**。

网页自动提取 Page ID、验证密钥能否读取该页面，然后加密保存在服务器的 SQLite。**验证只检查读取权限；如果未开启插入权限，实际收藏时仍可能失败。** Notion 密钥不会返回浏览器，也不要把它提交到 GitHub。

**Render 免费版建议保留备用环境变量**：`NOTION_TOKEN` 和 `NOTION_PARENT_PAGE_ID`。如果网页配置与环境变量同时存在，优先使用网页配置；当免费实例丢失本地 SQLite 后，可回退到环境变量配置。不需要在 Render 修改配置才能使用网页连接功能。

## 3. iPhone 两个独立快捷指令（推荐）

**不需要弹出选择菜单。** 在 iPhone 的 X / TikTok 分享菜单里，按当下意图直接选其中一个：

- **「收藏到 X Vault · 稍后看」**：X 图文、长文、视频，以及 TikTok 公开视频都保存到 Notion，不下载视频。X 视频保存正文、封面、原帖、可解析的视频 MP4/HLS 直链；TikTok 保存标题、作者、原视频、封面和可解析的 MP4 直链。
- **「X Vault · 下载视频到相册」**：只下载 X/TikTok 视频；MP4 保存到 iPhone 相册，非 MP4（ZIP/WebM 等）保存到「文件」。对不含视频的 X 帖子明确报错，不会误收藏。

**视频 CDN 直链可能很快过期**，且有些链接需要特定请求头，不能代替稳定的原帖/视频链接；Notion 中两种链接都会保留。短视频不会被上传到 Notion，也不会被下载到 Render 的长期存储。

仓库提供两个快捷指令的生成脚本：`ios/build_shortcut_later.py` 和 `ios/build_shortcut_video.py`。在 Mac 项目根目录运行：

```bash
python3 ios/build_shortcut_later.py
python3 ios/build_shortcut_video.py
shortcuts sign --mode anyone --input ios/X-Vault-Read-Later.unsigned.shortcut --output ios/X-Vault-Read-Later.shortcut
shortcuts sign --mode anyone --input ios/X-Vault-Video-Photos.unsigned.shortcut --output ios/X-Vault-Video-Photos.shortcut
```

通过 AirDrop 将两个已签名 `.shortcut` 发送到 iPhone，分别导入。导入时都要填写自己的 Render 接口 `https://你的服务名.onrender.com/api/shortcut/save` 和 `APP_TOKEN`（仅输入密钥，不加 `Bearer`）。文件不提交 GitHub，避免泄露个人 Token。

旧版「收藏到 X Vault」「视频存本机」快捷指令继续可用，但想要清晰区分下载和收藏，建议使用上述两个新入口。**首次给 TikTok 收藏时应确认 Notion 连接正常。** Render Free 的 SQLite 重置后，可通过 `NOTION_TOKEN` / `NOTION_PARENT_PAGE_ID` 环境变量回退。

**X Articles 配图**：按原文顺序生成真正的 Notion 图片块；单张图片 **≤4 MiB 且不超过工作区上传限额** 时，优先上传到 Notion 保存；更大的图片或无法上传的图片则直接引用 X 官方图片 CDN 地址。服务器会优先参考 `Content-Length`，实际下载过程也有严格大小限制。大图外链可能失效或受限，Notion 页面仍保留原帖链接。已保存的旧文章不会自动更新。

## 4. TikTok 视频解析下载

打开 X Vault 网页首页的「TikTok 视频解析下载」，粘贴 `https://www.tiktok.com/@用户/video/数字ID` 或 `https://vm.tiktok.com/...` / `https://vt.tiktok.com/...` 公开视频分享链接，点击「解析视频」查看作者/标题/时长，再点「下载到本机」。服务器生成 **5 分钟有效、仅可使用一次**的临时下载链接；完成传输后清理暂存文件，不写入 Notion，也不会存入 X 收藏数据库。

已安装「下载视频到相册」快捷指令的 iPhone 用户可以直接从 TikTok 分享并下载；若只想以后再看，则选「收藏到稍后看」，不会下载视频。如果仍用旧版 Notion 快捷指令，则会提示更换新版。TikTok 解析依赖 yt-dlp；若需要登录、存在地区限制、被封禁或风控拦截，无法保证下载成功。服务端当前单视频文件大小上限 **150 MB**（如 `MAX_FILE_MB` 更低，则以更低值为准）；大视频也可能超过 Render Free 的请求与资源限制。

## 5. 不使用 Render：Docker 本地部署

```bash
cp config.example .env
openssl rand -hex 32       # 将生成的字符串填入 .env 的 APP_TOKEN
docker compose up -d --build
```

然后访问 `http://localhost:8000`。本地 Docker 默认使用命名卷保存 `/data`，容器重新构建后仍保留归档；备份示例：

```bash
docker compose exec -T x-vault tar -czf - -C /data . > xvault-backup.tar.gz
```

远程手机分享需要公网可访问的 HTTPS 地址；请参照 [部署说明](RENDER-DEPLOY.md) 配置域名或反向代理。

## 注意事项

- **Render Free 没有持久磁盘**：实例休眠、重启或重新部署后，本地 SQLite、已下载媒体、待处理队列以及网页保存的 Notion 设置可能丢失；已经写入 Notion 的内容仍在 Notion。需要可靠长期归档，应选用持久化存储。
- 第三方 X 解析接口可能故障、限流、缺失 Thread，或无法返回部分 X Articles 的完整正文；受保护、已删除及限制访问的内容不保证成功。已保存到 Notion 的旧页面不会因为升级自动补全文本；需重新归档并自行处理旧页面。
- 视频下载需要服务器带宽及 FFmpeg；免费服务有资源和文件大小限制。Notion 文件上传受账户额度限制。
- `APP_TOKEN` 是整个私人服务的访问密钥，请妥善保管。网页保存的 Notion 密钥使用其派生密钥加密，因此**更换 APP_TOKEN 后需要重新保存 Notion 配置**。
- 本项目用于保存你有权访问和使用的内容，不绕过 DRM、私密账号或付费限制。

## 技术依赖与致谢

感谢以下项目和服务为 X Vault 提供基础能力：

- [FxEmbed / FxTwitter](https://github.com/FxEmbed/FxEmbed)：公开 X 帖子及 Thread 元数据解析（第三方服务，非 X 官方 API）。
- [yt-dlp](https://github.com/yt-dlp/yt-dlp)：X、TikTok 公开视频提取与下载。
- [FFmpeg](https://ffmpeg.org/)：视频转码和音画合并。
- [FastAPI](https://fastapi.tiangolo.com/)：Web API 框架。
- [Notion API](https://developers.notion.com/)：个人收藏页面同步。

## 开源许可

X Vault **自有代码**采用 [MIT License](LICENSE)。第三方项目、API 与软件包保留各自的许可及使用条款；尤其 FFmpeg 的许可证取决于实际构建方式。X Vault 不隶属于 X、Notion 或上述项目。

## 测试

```bash
pip install -r requirements.txt pytest httpx
pytest -q
node tests/share_flow.test.cjs  # 可选：网页版分享流程测试
```

测试使用模拟数据；真正上线后还需用自己的 Render 服务、Notion 页面和公开 X 帖子进行一次端到端测试。
## V2 Notion 收藏数据库

连接 Notion 后，前往 `/setup/notion` 点击「一键创建收藏数据库」，服务端在普通父页面下创建 **X Vault 收藏库** 与数据源，后续 X、TikTok 收藏保存为数据库条目。V2.1 的字段与表格列顺序为：标题、作者、来源、内容类型、阅读状态、用途、分类、原文链接、收藏时间、AI关键词、AI摘要。阅读状态默认「待读」，由用户自行改成已读/已实践。AI 完全可选，当前不调用任何模型；分类及摘要可先留空，支持后续扩展。已有普通页面请自行复制到新数据库，无需自动迁移。后端尝试自动创建「待阅读」「待实践」「已读归档」三个筛选视图；Notion 不允许建视图时数据库仍可用，用户可以在 Notion 中手动建立。

Render 免费实例的 SQLite 持久性不保证，部署重置可能导致数据库绑定丢失；创建前务必检查 Notion 是否已有收藏库，避免重复新建。

Render 免费服务若重置 SQLite，先重新验证 Notion Token 和授权父页面，再在同一设置页面填入已有 **X Vault 收藏库** 数据库链接，点击「连接已有收藏库」恢复数据源绑定，避免重复建库。

## V2.1 阅读排版与已有数据库升级

- **作者**：X 收藏写入显示名称和 @用户名；TikTok 写入解析出的作者，缺失时标记为「未知」。
- **Article**：顶部展示标题、作者与来源；正文标题、列表、引用和代码生成对应的 Notion 块，空行整理为独立段落，长段落在句子边界附近分块。目录可跳转到章节，正文图片保持原位置，原有小图上传 / 大图外链策略继续有效。
- **Thread**：多个可获取的同作者帖子自动识别为 Thread；目录导航与 1/N、2/N 等章节编号对应各段，引用帖单独标记且不占编号。单帖、只有引用帖或不同作者回复不误判为 Thread。第三方接口仍不保证完整性。
- **升级现有库**：在 `/setup/notion` 点击「更新收藏库字段与列顺序」，原库补充作者列，将「关键词」「AI 摘要」按原字段 ID 改名为「AI关键词」「AI摘要」，保留已有值、分类、阅读状态和自定义字段。表格视图使用 [Notion Views API](https://developers.notion.com/guides/data-apis/working-with-views) 调整列顺序，保留筛选、排序、列宽和可见性；AI 字段置后。其他视图类型与条目页的自定义布局保留原设置。
- 新收藏会先检查并补齐所需字段；需要 Notion 连接的更新内容权限。字段升级失败时停止创建新收藏，避免产生空条目；仅视图列顺序更新失败时显示提示，可重试按钮或手动调整。已有普通页面和旧收藏正文不会自动改写。

## 小红书与公众号收藏

沿用现有「收藏到稍后看」和「下载视频到相册」快捷指令，不需要重新导入、修改地址或 Token。网页原有输入框也可粘贴分享文案。

| 内容 | 收藏到稍后看 | 下载视频到相册 | 网页解析并收藏 |
| --- | --- | --- | --- |
| 小红书图文 | 标题、作者、正文、按原顺序排列的图片、原文链接写入 Notion | 提示改用收藏快捷指令 | 写入 Notion |
| 小红书视频 | 保存说明、封面、原文及可提取的临时视频链接；不下载视频 | 单视频临时下载，交给原快捷指令保存 | 选择上传 Notion 或下载到本机 |
| 公众号文章 | 标题、作者、正文、原位置图片、原文链接写入 Notion | 提示改用收藏快捷指令 | 写入 Notion |

- 支持小红书笔记长链、`xhslink.com` 短链和公众号 `/s/…`、`/s?__biz=…` 文章链接；保留解析所需的平台签名参数。
- 只读取公开页面，不使用登录 Cookie，不绕过验证码。登录限制、动态加载或解析不到正文时明确失败，不把空页面当作收藏成功。
- 图片以平台原图链接保存，可能受防盗链及有效期影响；公众号内嵌视频保留原文观看提示。本地模拟测试不能代替真实分享链接、Notion 图片显示和 iPhone 保存验收。
- 小红书和公众号直接写入同一 Notion 收藏库，无需重建库；不会再退回父页面下创建独立页面。收藏结果提供 Notion 页面链接；目前不会加入仅用于 X 的本地归档列表。
- 小红书下载凭据五分钟有效、仅可用一次；下载并发最多两个，单文件最多 150 MB（或服务器设置的更小值），成功或失败后都清理临时文件。Notion 上传仍受账户文件上限约束。
- Notion 页面已创建但正文或视频未完整写入时返回 `partial` 和页面地址，请先检查页面，避免重复收藏；没有确认写入成功不会返回 `complete`。
- 服务升级后才会生效；本地测试通过不代表 Render 已部署或真实平台已验收。无需改动现有快捷指令文件及用户配置。

### 真实链接验证状态（2026-12-09）

使用用户提供的两个小红书 `/m/` 分享短链（一条图文、一条视频）及一篇公众号文章进行了未登录服务端验证：

- 小红书图文：成功提取正文和 5 张图片。
- 小红书视频：成功识别说明、封面和播放地址，并临时下载 5.36 MiB 的 MP4；验证后自动删除。
- 公众号文章：成功提取标题和 33 个内容块，其中包含 7 张图片。

采用普通 iPhone Safari 请求头，并同时兼容小红书手机页面的 `noteData.data.noteData` 与桌面页面的 `note.noteDetailMap`。仅发送简化请求头时曾遇到登录或验证码跳转，不能据此认定公开内容必须登录。遇到平台验证仍会明确失败，不创建空收藏。

144 项 Python 测试、9 个网页流程场景通过。以上验证未登录平台、未使用用户 Cookie，也未写入真实 Notion；Render 网络环境、Notion 实际图片显示及 iPhone 相册保存仍需分别验证。

### 公众号正文与排版

公众号收藏以文字正文为主，不将文章仅保存成图片：

- 正文保留为可编辑、可搜索的 Notion 文字，支持标题层级、段落、段内换行、加粗、斜体、下划线、删除线、链接、引用、列表及代码块；图片按原文位置插入。
- 页面同时提供可展开的「查看原文排版」，上传经过安全清理的 HTML 副本，以保留原文的内联字体、颜色、对齐、间距和图文布局。移除脚本、事件及非必要外部资源，不运行公众号网页脚本。
- 原排版副本不是整张长截图；文字仍是 HTML 文字。依赖外部样式、特殊字体或互动组件的效果不保证完全复刻。图片仍可能受平台防盗链影响。
- 排版副本上传失败时，仍写入可编辑正文和图片，并返回部分完成提示。实际嵌入显示需在 Notion 中验证。
- 用户提供的文章实测获得 1,132 个正文字符、26 个文字段落、7 张图片及 15 个加粗片段；忽略排版空白后，提取文字与原文正文一致。

### 自动找回原有收藏库

公众号与小红书收藏优先复用已绑定的数据库。若 Render 重启后本地绑定丢失，会在已授权父页面的直接子数据库中查找唯一的「X Vault 收藏库」（也支持名称 X Vault / x-vault），校验父页面、必需字段和唯一数据源后恢复绑定。不会新建第二个库，也不会把收藏作为独立页面放到父页面底部。

无法访问、没有匹配库、有多个同名库或多个数据源时，提示使用设置中的「连接已有收藏库」，本次不创建收藏。绑定恢复后，X/TikTok 也会复用同一已保存的数据源。公众号记录自动写入标题、作者、来源=公众号、内容类型=文章、原文链接和阅读状态=待读；正文及原排版副本保留在该数据库记录内部。已有独立页面不会被批量移动或改写。

### 线上链接问题定位

Render 设置的 `RENDER_GIT_COMMIT` 有效时，公开 `/health` 返回 `revision`（提交号前 8 位），便于确认自动部署是否已经生效。平台跳转到不支持的页面时，会明确提示「分享链接已识别，但平台跳转到了无法解析的页面」，不再误报为用户没有提供笔记链接；提示不包含跳转中的签名或验证参数。支持分享链接后直接附带中文括号说明。

### 小红书双域名兼容

支持 `xiaohongshu.com`、`www.xiaohongshu.com`、`rednote.com`、`www.rednote.com` 的笔记正文地址；短链跨这两组域名跳转时继续按小红书解析，保留 `xsec_token` 等访问签名。Rednote 的 `/en/`、`/zh-CN/`、`/zh-TW/` 正文路径也可识别。网页分享入口和视频一次性下载凭据沿用同一规则；不接受仿冒域名、任意子域名或非标准端口。

### 小红书媒体保存修正

作者同时兼容 `nickname` 和手机页面的 `nickName` 字段。小红书图片优先下载、校验文件内容后上传为 Notion 托管图片，按原顺序插入；单图最多 4 MiB，超限或上传失败时回退为平台外链并返回部分完成提示。图片中转后清理临时文件。

小红书视频下载地址明确以 `/video.mp4` 结尾，响应携带视频 MIME 和文件名；下载器仅选择 MP4，并检查实际文件头，拒绝 ZIP/HTML 冒充视频。旧下载地址仍可使用。`x-数字.zip` 是 X 视频接口的打包文件名，不是小红书接口的输出；遇到该文件需核对实际分享输入与快捷指令调用路径，不能靠重命名修复。

### Rednote 媒体域名与标题标识

小红书媒体地址同时兼容 `xhscdn.com`、`rednotecdn.com` 及原图域名 `ci.xiaohongshu.com`；正文域名和媒体域名分别验证，仿冒后缀仍被拒绝。视频解析阶段的安全错误会通过下载接口返回具体提示，不再全部隐藏为同一个错误。

公众号和小红书的新收藏数据库标题分别使用 `公众号｜原标题`、`小红书｜原标题`，与 X/TikTok 的来源标识一致。正文一级标题仍保留原标题；不批量改写已有收藏。

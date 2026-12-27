# Vyo for Kodi

基于 **Emby for Kodi Next Gen (`plugin.service.emby-next-gen`)** 集成 Muvyo MCP 能力的 Kodi 插件，并通过 GitHub Pages 提供官方在线更新源（`repository.vyo`）。

## 首次在线安装（无需本地上传 zip）

1. 打开 Kodi → **设置** → **文件管理器** → **添加源**。
2. 路径填入：`https://wangjh9712.github.io/kodi-vyo/`，名称随意（如 `Vyo`）。
3. 返回 **插件** → **从 ZIP 文件安装** → 选择 `Vyo` → 点击 `repository.vyo-1.0.0.zip` 安装仓库。
4. 安装完成后，进入 **从库安装** → **Vyo Kodi Repository** → **视频插件 / 服务** → 安装或更新 **Vyo for Kodi (Emby Next Gen)**。

## 已有旧版（`12.5.5-vyo.1`）用户迁移

如果之前通过本地 zip 安装过 `12.5.5-vyo.1`：

1. 按上方步骤安装 `repository.vyo-1.0.0.zip`。
2. 在 **Vyo Kodi Repository** 中检查更新，并安装一次 `12.5.5-vyo.2`（或开启 Kodi 插件自动更新）。
3. 之后每次新版本推送到 `main`，Kodi 即可自动检测到更新并在线升级。

## 开发者发版流程

1. 修改 `plugin.service.emby-next-gen/` 中的代码。
2. 同步递增以下两处版本号：
   - `plugin.service.emby-next-gen/addon.xml` 中的 `version="..."`
   - `plugin.service.emby-next-gen/vyo/__init__.py` 中的 `VYO_VERSION = "..."`
   （CI 会校验两者一致。）
3. 提交并推送至 `main` 分支：GitHub Actions 会自动运行 `scripts/build_repo.py --out _site --verify` 打包、生成 SHA-256 校验并发布到 GitHub Pages。

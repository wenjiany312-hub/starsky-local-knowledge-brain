# macOS Developer ID 候选构建与验收

面向 macOS 14+ Apple Silicon。使用原生 Swift 启动器和只读程序资源，用户在 Finder 将应用拖入 Applications 后再启动。应用和磁盘映像都使用 Developer ID Application。相较系统级 PKG，这条路径省去 Developer ID Installer、安装器脚本和管理员身份下的依赖安装。若客户要求 MDM 或全机部署，再评估 PKG。

现有 Git 或 ZIP 版先用「停止本地服务」退出，保留旧程序和资料，更新指向旧程序的替身或 Dock 项。原生版不会接管旧的桌面快捷方式。默认资料目录仍为 `~/Library/Application Support/StarskyBrain`，保留 STARSKY_DATA_DIR 逻辑。便携模式用户须先备份并单独处理旧程序目录里的数据。原生包不包含用户配置、模型、Git 或虚拟环境。升级请手动下载替换应用。

首次启动在用户确认后下载固定版 uv，并核对 GitHub 发布资产的 SHA-256。独立 Python 3.12 与冻结依赖位于 `~/Library/Application Support/StarskyBrainRuntime/<版本>-<锁文件摘要>`，只在缺少可运行环境时安装。使用本地关键词检索无需模型。此流程需要能访问 GitHub、Python 下载源和 PyPI。下载的运行环境不会随 DMG 一同获得公证。当前候选未验证无命令行工具的系统，须用未安装开发工具的干净 Mac 验收。旧版应用内严格离线设置不控制安装程序的依赖下载。

## 构建

在项目根目录使用 Python 3.11+ 和含 Swift 编译器、notarytool、stapler 的 Apple 工具链。输出必须是尚不存在的仓库外目录。先执行本地预检。

```bash
xcrun --find swiftc
xcrun --find notarytool
xcrun --find stapler
/bin/bash -n scripts/macos/bootstrap.sh
python3.12 scripts/pre_release_audit.py
python3.12 scripts/macos/build.py /tmp/Starsky-Mac-unsigned
```

未指定证书时仅有 Apple Silicon 链接器自动生成的 ad hoc 签名。带 UNSIGNED 的 DMG 只供开发机检查，不能公开。不得移除隔离属性或为验收关闭系统安全机制。

## 经发布负责人授权后签名和公证

在证书已就绪的受控 Mac 上，将 SIGN_IDENTITY 设为 Developer ID Application 完整证书名称，NOTARY_PROFILE 设为已配置的本地公证配置名称。无需把账号、密码或私钥放进仓库。先确认项目版本与发布标签、启动器及最终产物文件名一致。以下示范使用当前候选版本。若版本改变，同步修改 DMG 文件名。签名步骤会请求时间戳，公证步骤会将 DMG 交 Apple 审查。

```bash
set -euo pipefail
: "${SIGN_IDENTITY:?}" "${NOTARY_PROFILE:?}"
OUT="$(mktemp -d /tmp/Starsky-signed.XXXXXXXX)/release"
python3.12 scripts/macos/build.py "$OUT" --identity "$SIGN_IDENTITY"
APP="$OUT/image/星空知识大脑.app"
DMG="$OUT/Starsky-Knowledge-Brain-macOS-arm64-0.7.1.dmg"
codesign --display --verbose=4 "$APP"
codesign --verify --deep --strict --verbose=2 "$APP"
codesign --verify --strict --verbose=2 "$DMG"
xcrun notarytool submit "$DMG" --keychain-profile "$NOTARY_PROFILE" --wait --output-format json >"$OUT/notary.json"
test "$(plutil -extract status raw "$OUT/notary.json")" = Accepted
xcrun stapler staple "$DMG"
xcrun stapler validate "$DMG"
hdiutil verify "$DMG"
spctl --assess --type open --context context:primary-signature -vv "$DMG"
shasum -a 256 "$DMG"
```

只分发已附票的 DMG。用最终附票后的文件重新生成 SHA256SUMS。单独分发应用需要另行公证与附票。失败时用 notarytool log 查询对应提交，修复后重新构建，保留上一次可用版本。

## 官网下载隔离实机验收

用干净账户从正式下载入口通过 Safari 下载到空目录。保留原始文件和系统提示，验证摘要与隔离标记。使用 Finder 双击 DMG，将应用拖入 Applications。已有同名应用请先备份并退出，勿覆盖未备份的应用。对下载件和已复制的应用执行以下检查。

```bash
: "${DOWNLOADED_DMG:?}"
xattr -p com.apple.quarantine "$DOWNLOADED_DMG" >/dev/null
shasum -a 256 "$DOWNLOADED_DMG"
xcrun stapler validate "$DOWNLOADED_DMG"
spctl --assess --type open --context context:primary-signature -vv "$DOWNLOADED_DMG"
codesign --verify --deep --strict --verbose=2 "/Applications/星空知识大脑.app"
spctl --assess --type execute -vv "/Applications/星空知识大脑.app"
```

Finder 双击复制后的应用，确认系统认可开发者，再检查首次联网、取消重试、原资料保留、同版本二次启动、旧版本并存提示、关闭及离线重启。只使用合成文件测试扫描和直搜。核对应用标题栏及本机 /api/health 版本。出现系统拦截、依赖下载失败或版本错误时停止推广。

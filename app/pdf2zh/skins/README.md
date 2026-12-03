# 独立皮肤系统

皮肤只管理展示，不调用翻译、预览、导出或 API 服务。

- `base.css`：共用布局及经典浅色、暗色变量。
- `catalog.json`：皮肤 ID、名称、CSS 文件及桌面工具栏配色。
- `kitty.css`：Hello Kitty 风格装饰与两套配色；PDF 页面保持白底和原始颜色。
- `kitty-reading.svg`：本地 Q 版阅读形象，只用于页头和文档空白状态，通过 `skin-asset:` 引用自动嵌入；不会覆盖 PDF 或设置文字。
- `classic.css` / `owl-navigator.svg`：经典「航海书房」皮肤，包含蓝绿与深海配色、黄铜色细线及抱书猫头鹰；角色仅出现在页头和空白预览区。
- `bamboo.css` / `panda-scholar.svg`：「竹影书斋」皮肤，米白、墨绿配色，熊猫与竹节角饰；文字区保持纯色，窄窗口隐藏页头立绘。
- `controls.css` / `controller.js`：皮肤选择、立即应用和偏好保存。
- `../skin_system.py`：读取目录，将资源嵌入 Gradio；离线运行不依赖外部图片或字体。

皮肤与浅色/暗色模式相互独立。桌面端偏好存储于应用设置文件的 `skin` 字段；普通浏览器使用 localStorage。默认 `kitty`，经典皮肤为 `classic`。

新增皮肤：创建 CSS 并在目录中登记；使用 `:root[data-app-skin="你的ID"]` 限定样式，暗色增加 `[data-app-theme="dark"]`。桌面工具栏可选 `native.light` 和 `native.dark` 六个颜色字段。桌面端自动读取目录中的 ID（限小写字母、数字、连字符及下划线），不再维护额外的固定名单。构建脚本自动复制整个 skins 文件夹。不要修改 PDF 图像颜色、翻译逻辑或用户文件。

此皮肤为非官方主题，未使用远程资源或官方图像文件。

布局统一由 layout.css 管理，并在装饰皮肤之后载入。左侧采用固定行网格（设置滚动区、状态、动作、说明），皮肤文件不再承担卡片尺寸管理。窗口不足时滚动整页，放大预览单独滚动。

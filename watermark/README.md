# 快捷水印

给图片批量添加防去除水印的 Windows 小工具。图形界面操作，一次最多处理 10 张图片。

## 功能

- 弹窗设置：水印文字、字号、颜色、排版、透明度，均带默认值
- 四种排版：平铺、居中大字、对角线、四角
- 实时预览第一张图片的效果
- 输出文件名自带水印内容和日期：`原文件名_watermarked_水印内容_YYYYMMDD.扩展名`
- 支持 jpg / jpeg / png / webp / bmp / tif，保留原格式与画质，不覆盖原图
- 自动处理 EXIF 方向，透明 PNG 自动铺白底
- 写入版权元数据（JPEG 注释 + EXIF、PNG 文本块）便于溯源

## 使用

### 方式一：下载 exe（推荐，免安装）

到 [Releases](../../releases) 下载 `watermark.exe`，双击运行即可，无需安装 Python。

### 方式二：运行源码

需要 Python 3.9+ 和 Pillow：

```bash
pip install pillow
python watermark_gui.pyw
```

也可以双击 `一键水印.bat`，它会优先启动同目录的 `watermark.exe`，否则自动查找本机 `pythonw.exe` 来运行脚本。

## 参数默认值

| 项目 | 默认 |
|---|---|
| 水印文字 | 仅供展示 · 禁止盗用 |
| 字号 | 60 |
| 颜色 | #FFFFFF（带取色器） |
| 排版 | 平铺 |
| 透明度 | 25% |
| 增强防去除 | 开启 |

## 防去除说明

增强模式做了以下处理，用来提高去除成本并留下破坏痕迹：

- 全图平铺覆盖，裁剪也无法去掉
- 每个水印随机偏移、旋转、透明度扰动，破坏固定模板
- 字形边缘加入透明度噪声，水印掩膜不干净
- 全图加入极轻颗粒，干扰修补和去噪

**注意**：可见水印无法保证 100% 不可去除。需要真正鲁棒的版权保护，请使用频域数字水印方案。

## 自己打包 exe

```bash
pip install pyinstaller pillow
pyinstaller --onefile --windowed --name watermark watermark_gui.pyw
```

打包后如果提示缺少 Tcl/Tk，需要额外把 `tcl86t.dll`、`tk86t.dll`、`zlib.dll` 加进打包：

```bash
pyinstaller --onefile --windowed --name watermark \
  --add-binary "path/to/tcl86t.dll;." \
  --add-binary "path/to/tk86t.dll;." \
  --add-binary "path/to/zlib.dll;." \
  watermark_gui.pyw
```

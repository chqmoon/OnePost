# OnePost

> 从 Markdown 到可发布稿件：一条属于你自己的内容预处理流水线。

OnePost 是一个自托管的内容预处理工具。它以 Markdown 为写作源头，把
「图片优化 → 格式转换 → 发布预备」串成一条可编排的流水线。

目前已实现两个工位：

- **智能文档压缩**：给一个 docx 和目标大小，用自适应算法在最大化保留
  画质的前提下压到目标体积以内；
- **Markdown → docx 转换**：自动下载图床图片、用 pandoc 无损嵌入，支持
  「无损转换」与「压缩到目标」两种模式。

所有处理都在本地 / 容器内完成，不依赖任何外部 API 或大模型。

## 功能特性

- **目标驱动压缩**：不是固定 quality，而是在目标体积约束下搜索最优质量，
  分类处理照片 / 截图 / 透明图 / GIF，压完更大则保留原图
- **双模式转换**：无损转换（原图直嵌、零画质损失）/ 压缩到指定大小
- **GIF 保动画**：全程保留动图帧
- **Web UI + REST API**：暗色 / 明亮双主题，零构建依赖
- **自托管、隐私优先**：文件不出本机，仅 Markdown 图床图片需要联网下载

## 快速开始

### 方式一：Docker Compose（推荐）

需要一台装有 Docker 的机器（NAS、服务器或 PC 均可）。镜像已发布在 Docker Hub，
无需本地构建。

1. 准备目录：

   ```bash
   mkdir -p ./onepost/uploads ./onepost/results
   chmod -R 755 ./onepost
   ```

2. 新建 `docker-compose.yml`（把 `stark324` 换成你的镜像命名空间）：

   ```yaml
   services:
     onepost:
       image: stark324/onepost:latest
       container_name: onepost
       ports:
         - "8188:8000"        # 左边端口可按需修改
       volumes:
         - ./onepost/uploads:/app/uploads
         - ./onepost/results:/app/results
       environment:
         - ONPOST_UPLOAD_DIR=/app/uploads
         - ONPOST_RESULT_DIR=/app/results
         - TZ=Asia/Shanghai
       restart: unless-stopped
   ```

3. 启动：

   ```bash
   docker compose up -d
   ```

4. 浏览器打开 `http://<你的主机IP>:8188`，右上角显示「服务在线」即成功。
   访问 `/docs` 可查看交互式 API 文档。

> 若想自己构建镜像，把上面 `image:` 一行换成 `build: .`，启动命令改为
> `docker compose up -d --build`。部署细节与排错见 [DEPLOY.md](DEPLOY.md)。

### 方式二：本地开发

```bash
cd backend
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app:app --reload --port 8000
```

需要 Python 3.11+。pandoc 由 `pypandoc-binary` 提供，无需单独安装。

## 使用说明

**docx 压缩**：上传 docx → 设定目标大小 → 下载压缩结果。

**Markdown 转换**：上传 md → 选择转换方式 → 下载 docx。

- **无损转换**：图床图片原样嵌入，体积取决于图片本身，零画质损失；
- **压缩到目标**：生成 docx 后若超过目标，自动调用压缩引擎压到目标内。

上传文件与结果文件同名，便于辨认。Web UI 提供暗色 / 明亮双主题。

## REST API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查 |
| POST | `/api/analyze` | 上传 docx，返回体积与图片画像 |
| POST | `/api/compress` | 上传 docx + 目标大小，返回压缩文件 |
| POST | `/api/analyze-md` | 上传 md，返回图片数量与原图预估体积 |
| POST | `/api/convert-md` | 上传 md，转换并按需压缩 |
| GET | `/api/job/{id}` | 轮询任务进度 |
| GET | `/api/download/{id}` | 下载结果文档 |

详见 `/docs` 的 Swagger 文档。

### Markdown 转换的双分支逻辑

上传的 md 中 `![](图床URL)` 会被下载原图、由 pandoc 无损嵌入 docx。随后按**实际生成的 docx 体积**决策：

- ≤ 目标 → **无损交付**：原图直接嵌入，零画质损失
- > 目标 → **转换 + 压缩**：复用 docx 压缩引擎压到目标内（pandoc 嵌入是无损搬运，不会二次损画质）

GIF 动图全程保帧；图床下载失败会明确报错而非静默丢图。

## 技术栈

- 后端：Python 3.11+ / FastAPI / Pillow / pandoc（pypandoc-binary，自带静态二进制）
- 前端：原生 HTML + CSS + JS（零构建依赖，轻量好维护）
- 部署：Docker 镜像（Docker Hub 可直接拉取），单端口

## 隐私说明

文件处理、图片压缩与格式转换全部在本地 / 容器内完成，不外传、不调用任何外部 API 或大模型。
唯一的网络出口是 **Markdown 模式下载图床图片**；docx 压缩模式可完全离线使用。
base64 内联图或纯文字 md 也可离线转换。

## License

MIT © Stark-C

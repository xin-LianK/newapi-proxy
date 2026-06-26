# NewAPI 上游广告清洗代理

这个代理放在 NewAPI 和真实上游之间，用来删除上游响应中夹带的固定广告文本。它不修改 NewAPI 源码。

## 使用方式

1. 编辑 `docker-compose.yml`，把 `UPSTREAM_BASE_URL` 改成你的真实上游地址。

   示例：

   ```yaml
   UPSTREAM_BASE_URL: "https://api.your-upstream.com"
   ```

2. 启动代理：

   ```bash
   docker compose up -d --build
   ```

3. 在 NewAPI 渠道里，把原来的上游地址改成代理地址。

   如果 NewAPI 和这个代理在同一个 Docker Compose 网络里，推荐填：

   ```text
   http://newapi-ad-filter-proxy:8080
   ```

   如果 NewAPI 不是同一个 compose，但都在同一台宿主机，可以填宿主机 IP：

   ```text
   http://宿主机IP:8080
   ```

   不建议在容器里填 `http://127.0.0.1:8080`，因为那通常指 NewAPI 容器自己，不是宿主机或代理容器。

4. NewAPI 渠道里的 key、模型等配置保持原样。代理会原样转发请求头，包括 `Authorization`。

## 配置项

| 环境变量 | 说明 | 默认值 |
| --- | --- | --- |
| `UPSTREAM_BASE_URL` | 真实上游地址，必填 | 无 |
| `BLOCK_DOMAINS` | 命中后删除整行/整句的域名特征，按行分隔 | `dc.hhhl.cc` |
| `BLOCK_KEYWORDS` | 命中后删除整句的广告关键词，按行分隔 | `记得加入新家园哦` 等 |
| `BLOCK_PATTERNS` | 额外要直接删除的固定文本，按行分隔 | `dc.hhhl.cc` 相关文本 |
| `LISTEN_HOST` | 监听地址 | `0.0.0.0` |
| `LISTEN_PORT` | 监听端口 | `8080` |
| `REQUEST_TIMEOUT_SECONDS` | 单次请求超时 | `600` |

## 流式响应说明

代理会边读边清洗 `text/event-stream`，同时保留一小段缓冲区来处理广告文本被拆到多个 chunk 的情况。这样基本还能保持流式体验，但会有很小的输出延迟。

如果上游频繁变体广告，优先把稳定的域名加进 `BLOCK_DOMAINS`。命中域名后，代理会删除包含该域名的整行或整句，而不是只删 URL。
也可以把稳定话术加进 `BLOCK_KEYWORDS`。命中关键词后，代理会删除包含该关键词的整句。

```text
https://dc.hhhl.cc
dc.hhhl.cc
记得加入新家园哦
```

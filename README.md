# 灯坡 · 自行车夜骑补给点特征服务

东堤骑行夜巡组的 6 名值守员每晚测量补给点灯光和坡度。接线端要同时服务旧码表和新手机，巡检表会混用百分比、角度、毫勒克斯和英尺烛光。若把流明误当作路面照度，或缓存继续推荐已经关闸的坡道，骑手可能按错误指引进入堤岸。灯坡保留原始测量包，按客户字段版本给出带证据、带时效的候选，并将需人工确认的站点单独列出。

## 快速使用

```sh
python3 -m app demo
python3 -m unittest -q
python3 -m app seed
python3 -m app call ride-advice --body '{"corridor":"EAST-LEVEE","at_m":1050,"direction":"outbound","version":"1.2","as_of":"2030-10-10T20:00:00+08:00","require_water":true}'
docker compose up -d --build --wait
```

需要 Python 3.11.2 标准库。SQLite WAL 保留样本、工务指令、字段契约和投影。Docker 启动 HTTP 网关、API、缓存维护、快照和审计，网关端口以 `.env.example` 为准。可用 `python3 -m app commands --role operator` 查询本地指令，在 HTTP 下用 `/session` 交换凭据，并向 `/commands/ride-advice` POST 同样的结构化请求。

| 角色 | 值班任务 |
|---|---|
| viewer | 查询前方合格站点，核对亮度、坡度和绕行距离 |
| operator | 提交测量包、查看采样序号，拟定字段契约并比较客户端 |
| admin | 登记站点和测量设备，审核字段契约，签发关停与重开工务单 |

演示口令为 `viewer-demo`、`operator-demo` 和 `admin-demo`。见 [JSON 接口](docs/http.md) 与 [角色配置](docs/roles.md)。

## 夜巡交接

1. 18:40，夜巡组使用 GRADE-ROVER 在 Pine Sluice 测得坡比 0.032。
2. 19:00，LUX-RANGER 报亮度 27000 毫勒克斯，两条记录在 `survey-round.json`。
3. 20:00，旧码表请求 1.2。服务选择已发布的 1.1，输出 27 勒克斯和 3.2% 坡度。
4. 手机以 2.0 读取同一采样，收到毫勒克斯和角度字段；临时测试版 3.0 只得到值守确认指引。
5. 20:04，调度发现 `bad-light.json` 里有较新的流明数据，隔离该次观测并提示勿按旧亮度推荐。
6. 20:06，夜巡报告闸门硬件损坏，值班负责人签发关停指令。码表及手机均停止展示该站，缓存中的成功响应即刻失效。
7. 20:09，接线端只允许骑手向 Wren 值守亭问询。过期照度下服务不会给出自动停靠建议。

字段语义见 [字段契约](docs/feature-contracts.md)，排序及缓存细节见 [骑行建议](docs/nightly-advice.md)。源代码在 `domain/` 与 `runtime/`，复现用数据在 `fixtures/`。许可证为 [MIT](LICENSE)。

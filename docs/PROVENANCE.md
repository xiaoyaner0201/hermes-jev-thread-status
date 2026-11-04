# 协议与来源说明

本插件代码独立编写，没有复制第三方实现。以 MIT 许可证发布，见 LICENSE。

## Jev 协议

协议参考的是 ourines/hermes-jev 的 source/client.py：

- evaluate：TypeSafe POST /v1/systemone 的 model/state/questions 请求形状。
- _validate_questions：choice 的 criteria 是选项 ID → 描述，noul 使用 true/false criteria。
- _validate_response：返回 model、usage、answers；choice 的 choice/confidence/probabilities，以及 noul 的数值 noul（noul 没有 confidence）。
- README：官方固定 endpoint、jev-latest 与 TYPESAFE_API_KEY。

这里只借助它确认公开 wire schema，重新独立实现了异步连接复用、预算、失败校验和本地业务门槛，没有复制其客户端、路由代码或响应样例。tests/test_jev.py 的响应全部写明 LABELLED SYNTHETIC，并非真实调用抓包。

## Hermes

宿主 API、公共插件文档与源码基于 HEAD bf4cf32dc47f72e937ad8f925a365520c8ef5e74，官方文档入口：https://hermes-agent.nousresearch.com/docs。

原生测试复用只读宿主提供的 tests.fakes.fake_llm_provider 与 tests.fakes.platforms.discord_standin，直接导入而非复制到分发包。另有独立编写的 loopback-only socket tripwire 和最小 synthetic thread peer 适配。它们仅用于本地测试，不进入 thread_status wheel 的运行包，也不授权连接真实 Discord。

没有使用 diegomarino--kanban-task-threads 的源代码。没有复制第三方 SDK；运行时依赖由独立依赖声明与其自身许可证管理。

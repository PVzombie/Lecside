# 第三方许可说明

GPL-3.0-only 适用于本仓库中由 Lecside 项目创作的代码。第三方代码、模型配置及资源不被重新授权；其各自的版权和原许可仍然有效。

- faster-whisper、CTranslate2、Whisper small.en 等采用其各自的上游许可证；模型权重从固定上游版本取得，不随 Git 仓库分发。
- Python 及运行库组件的相关声明见 [client/third-party-licenses/](client/third-party-licenses/)。
- PyAV、FFmpeg、Intel/NVIDIA 原生运行组件及其他冻结、打包所涉及的许可文本/说明见 [licenses/packaging/](licenses/packaging/)。此源码仓库不附这些组件的已编译二进制。
- 原发行构建流程引用的第三方组件各自存在再分发义务。若基于本仓库分发新的预编译 GPL 安装包，应重新核查依赖、相应源代码及原生运行库的再分发条款。
- 官网的公开讲座素材属于单独的内容许可。第三方讲座原声与演示视频没有作为 GPL 源码的一部分授权。

本仓库不包含任何生产密钥、调用额度凭证或个人课堂记录。

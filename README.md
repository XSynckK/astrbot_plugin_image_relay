# 小号媒体转发

> 此插件是为了防止大号被封使用小号来搬图或者视频或者其他。

AstrBot 插件：指定用户发送图片、视频或合并转发的聊天记录时，自动转发到指定群聊；图片发送失败时按顺序旋转图片重试。仅面向 `aiocqhttp`（OneBot v11）平台。

## 配置项

在 AstrBot 管理面板的插件配置中修改，或直接编辑 `/AstrBot/data/config/astrbot_plugin_image_relay_config.json`。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `source_users` | `[]` | 只转发这些 QQ 用户发送的媒体；使用前必须填写 |
| `target_groups` | `[]` | 图片、视频和聊天记录会转发到这些群；使用前必须填写 |
| `forward_images` | `true` | 转发图片；失败时按配置角度旋转重试 |
| `forward_videos` | `true` | 转发视频；视频不做旋转处理 |
| `forward_chat_history` | `false` | 转发 QQ 合并转发的聊天记录（可选，默认关闭） |
| `private_only` | `true` | 仅私聊触发；关闭后群聊中符合源用户条件的媒体也会转发 |
| `stop_event` | `true` | 命中后阻止 LLM/其他插件继续处理，避免机器人额外回复 |
| `rotate_on_failure` | `true` | 仅图片：原图发送失败后旋转重试 |
| `rotate_angles` | `"90,180,270"` | 图片旋转角度顺序 |
| `image_format` | `"JPEG"` | 图片旋转后编码格式；GIF 动图保留 GIF |
| `jpeg_quality` | `90` | JPEG 质量（50-100） |

## 工作方式

1. 仅监听 `aiocqhttp` 平台。
2. 检查发送者是否在 `source_users` 中；`private_only=true` 时还要求是私聊。
3. 按 `forward_images`、`forward_videos`、`forward_chat_history` 三个开关提取消息中的图片、视频和聊天记录。
4. 图片通过 OneBot `send_group_msg` 以 `base64://` 发送；原图发送失败时，依次按 `rotate_angles` 旋转并重新编码，再尝试发送。
5. 视频优先通过 AstrBot 文件服务生成回调 URL 发送；未配置 `callback_api_base` 或发送失败时，自动回退到 `base64://`。
6. 聊天记录支持 QQ 合并转发（`Forward`）以及 AstrBot 的 `Node`/`Nodes` 组件：优先原样转发，必要时通过 OneBot `get_forward_msg` 拉取内容后使用 `send_group_forward_msg` 重发。
7. 多个目标群会逐个发送；某个群失败不会阻断其他群。
8. 所有角度和方式都失败时只记录错误日志，不向群里发送错误提示。

## 聊天记录说明

`forward_chat_history` 默认关闭，避免误转不需要的聊天内容。需要转发时在配置中开启：

```json
{
  "forward_chat_history": true
}
```

合并转发会以 QQ 聊天记录的形式发送，不会被当作图片旋转。聊天记录内部原有的图片、视频等内容会随聊天记录一起保留。

## 使用前配置

插件默认不填写任何 QQ 号，安装后需要在配置中填写源用户和目标群，例如：

```json
{
  "source_users": ["123456789"],
  "target_groups": ["987654321"],
  "forward_images": true,
  "forward_videos": true,
  "forward_chat_history": false
}
```

`source_users` 和 `target_groups` 都支持多个号码。配置保存并重载插件/重启 AstrBot 后生效。

## 隐私说明

插件不会主动把图片、视频或聊天记录保存到自己的目录；图片直接在内存中中转，视频可能需要由 AstrBot 下载到临时目录后才能发送。聊天记录通过 OneBot 转发，不记录消息内容。请只在信任的群聊中使用。

## 安装/更新

把插件目录放到 `/AstrBot/data/plugins/astrbot_plugin_image_relay`，然后重启 AstrBot 或重载插件。配置在重启/重载后生效。

## 更新记录

- `v1.1.0`：新增视频自动转发（默认开启）；新增聊天记录转发开关（默认关闭）；更新插件描述为“防止大号被封，使用小号搬图、视频或聊天记录”；图片旋转重试逻辑保持不变。
- `v1.0.0`：初始版本，支持指定用户私聊图片转发和图片旋转重试。

# 私聊图片转发

AstrBot 插件：指定用户私聊发送图片时，自动转发到指定群聊；原图发送失败时按顺序旋转图片重试。

## 配置项

在 AstrBot 管理面板的插件配置中修改，或直接编辑 `/AstrBot/data/config/astrbot_plugin_image_relay_config.json`。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `source_users` | `[]` | 只转发这些 QQ 用户的私聊图片；使用前必须填写 |
| `target_groups` | `[]` | 图片转发到这些群；使用前必须填写 |
| `private_only` | `true` | 仅私聊触发 |
| `stop_event` | `true` | 命中后阻止 LLM/其他插件继续处理，避免机器人额外回复 |
| `rotate_on_failure` | `true` | 原图发送失败后旋转重试 |
| `rotate_angles` | `"90,180,270"` | 旋转角度顺序 |
| `image_format` | `"JPEG"` | 旋转后编码格式；GIF 动图保留 GIF |
| `jpeg_quality` | `90` | JPEG 质量（50-100） |

## 工作方式

1. 仅监听 `aiocqhttp` 平台。
2. 检查发送者是否在 `source_users` 中；`private_only=true` 时还要求是私聊。
3. 提取消息中的全部 `Image` 组件。
4. 通过 OneBot `send_group_msg` 以 `base64://` 发送原图。
5. 原图发送失败时，依次按 `rotate_angles` 旋转并重新编码，再尝试发送。
6. 所有角度都失败时记录错误日志，不向群里发送错误提示。

## 使用前配置

插件默认不填写任何 QQ 号，安装后需要在配置中填写源用户和目标群，例如：

```json
{
  "source_users": ["123456789"],
  "target_groups": ["987654321"]
}
```

`source_users` 和 `target_groups` 都支持多个号码。配置保存并重载插件/重启 AstrBot 后生效。

## 隐私说明

插件只在内存中中转图片，不会主动保存图片文件；转发通过 OneBot 的 `base64://` 图片消息发送。

## 安装/更新

把插件目录放到 `/AstrBot/data/plugins/astrbot_plugin_image_relay`，然后重启 AstrBot 或重载插件。配置在重启/重载后生效。

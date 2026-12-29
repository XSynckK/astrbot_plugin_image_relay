"""私聊媒体转发插件.

指定用户发送图片、视频或聊天记录时，转发到指定群聊。
图片发送失败时自动旋转重试；视频发送失败时依次尝试文件服务和 base64。
仅面向 aiocqhttp（OneBot v11）平台。
"""

from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any

from PIL import Image as PILImage
from PIL import ImageSequence

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register
from astrbot.core import AstrBotConfig
from astrbot.core.message.components import Forward, Image, Node, Nodes, Video

DEFAULT_ANGLES = (90, 180, 270)


def _as_id_list(value: Any) -> list[str]:
    """将配置中的列表或逗号/空白分隔字符串统一为去重后的字符串列表。"""
    if value is None:
        return []
    if isinstance(value, str):
        raw = value.replace("，", ",").replace(";", ",").split(",")
        items = [part.strip() for part in raw]
        items = [item for chunk in items for item in chunk.split()]
    elif isinstance(value, (list, tuple, set)):
        items = [str(item).strip() for item in value]
    else:
        items = [str(value).strip()]
    result: list[str] = []
    for item in items:
        if item and item not in result:
            result.append(item)
    return result


def _as_angles(value: Any) -> list[int]:
    """解析旋转角度；非法或空配置回退到默认角度。"""
    if isinstance(value, str):
        parts = value.replace("，", ",").replace(";", ",").replace(" ", ",").split(",")
    elif isinstance(value, (list, tuple)):
        parts = list(value)
    else:
        parts = []
    angles: list[int] = []
    for part in parts:
        try:
            angle = int(str(part).strip()) % 360
        except (TypeError, ValueError):
            continue
        if angle and angle not in angles:
            angles.append(angle)
    return angles or list(DEFAULT_ANGLES)


def _encode_static(image: PILImage.Image, output_format: str, quality: int) -> bytes:
    """把静态图编码为 JPEG/PNG。"""
    out = io.BytesIO()
    if output_format == "JPEG":
        if image.mode in ("RGBA", "LA") or "transparency" in image.info:
            rgba = image.convert("RGBA")
            background = PILImage.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.getchannel("A"))
            image = background
        elif image.mode != "RGB":
            image = image.convert("RGB")
        image.save(out, format="JPEG", quality=quality, optimize=True)
    else:
        if image.mode not in ("RGB", "RGBA", "P", "L"):
            image = image.convert("RGBA")
        image.save(out, format="PNG", optimize=True)
    return out.getvalue()


def rotate_image(
    data: bytes, angle: int, output_format: str = "JPEG", jpeg_quality: int = 90
) -> bytes:
    """旋转图片并重新编码。

    GIF 动图会逐帧旋转并保留动画；普通静态图按 output_format 编码。
    """
    output_format = str(output_format or "JPEG").upper()
    if output_format not in ("JPEG", "PNG"):
        output_format = "JPEG"
    quality = max(50, min(100, int(jpeg_quality)))

    with PILImage.open(io.BytesIO(data)) as image:
        source_format = (image.format or "").upper()
        if source_format == "GIF" and getattr(image, "is_animated", False):
            frames: list[PILImage.Image] = []
            durations: list[int] = []
            for frame in ImageSequence.Iterator(image):
                rgba = frame.convert("RGBA")
                frames.append(
                    rgba.rotate(
                        angle,
                        expand=True,
                        resample=PILImage.Resampling.BICUBIC,
                        fillcolor=(0, 0, 0, 0),
                    )
                )
                durations.append(int(frame.info.get("duration", 100) or 100))
            if not frames:
                raise ValueError("GIF 没有可读取的帧")
            try:
                out = io.BytesIO()
                frames[0].save(
                    out,
                    format="GIF",
                    save_all=True,
                    append_images=frames[1:],
                    duration=durations,
                    loop=int(image.info.get("loop", 0) or 0),
                    disposal=2,
                    optimize=False,
                )
                return out.getvalue()
            except Exception as exc:  # 动图编码失败时退化为静态图，至少保证可发送
                logger.warning(f"[image_relay] GIF 旋转后重新编码失败，改为静态图: {exc}")
                return _encode_static(frames[0].convert("RGB"), "JPEG", quality)

        if image.mode == "P":
            # 保留透明信息，避免 PNG 调色板透明在旋转后丢失
            image = image.convert("RGBA")
        rotated = image.rotate(angle, expand=True)
        return _encode_static(rotated, output_format, quality)


@register(
    "astrbot_plugin_image_relay",
    "QQbot",
    "此插件是为了防止大号被封使用小号来搬图、视频或聊天记录；支持将指定用户发送的图片、视频和聊天记录转发到指定群，图片发送失败时自动旋转重试",
    "1.1.0",
)
class ImageRelayPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.source_users = _as_id_list(config.get("source_users", []))
        self.target_groups = _as_id_list(config.get("target_groups", []))
        self.forward_images = bool(config.get("forward_images", True))
        self.forward_videos = bool(config.get("forward_videos", True))
        self.forward_chat_history = bool(config.get("forward_chat_history", False))
        self.private_only = bool(config.get("private_only", True))
        self.stop_event = bool(config.get("stop_event", True))
        self.rotate_on_failure = bool(config.get("rotate_on_failure", True))
        self.rotate_angles = _as_angles(config.get("rotate_angles", "90,180,270"))
        self.image_format = str(config.get("image_format", "JPEG")).upper()
        if self.image_format not in ("JPEG", "PNG"):
            self.image_format = "JPEG"
        try:
            self.jpeg_quality = max(
                50, min(100, int(config.get("jpeg_quality", 90)))
            )
        except (TypeError, ValueError):
            self.jpeg_quality = 90

    @staticmethod
    def _check_result(result: Any) -> None:
        """检查 OneBot 调用结果，非成功状态抛出异常。"""
        if isinstance(result, dict):
            if result.get("status") == "failed":
                raise RuntimeError(f"OneBot 返回失败: {result}")
            retcode = result.get("retcode")
            if retcode not in (None, 0):
                raise RuntimeError(f"OneBot 返回 retcode={retcode}: {result}")

    async def _send_payload(
        self, bot: Any, group_id: str, payload: list[dict[str, Any]]
    ) -> None:
        """向目标群发送一条 OneBot 消息；非成功状态抛出异常。"""
        result = await bot.send_group_msg(group_id=int(group_id), message=payload)
        self._check_result(result)

    async def _send_image(
        self, bot: Any, group_id: str, image_bytes: bytes
    ) -> None:
        """通过 OneBot 发送一张图片；非成功状态抛出异常。"""
        encoded = base64.b64encode(image_bytes).decode("ascii")
        payload = [
            {"type": "image", "data": {"file": f"base64://{encoded}"}},
        ]
        await self._send_payload(bot, group_id, payload)

    async def _forward_to_group(
        self, bot: Any, group_id: str, data: bytes, image_index: int
    ) -> None:
        try:
            await self._send_image(bot, group_id, data)
            logger.info(
                f"[image_relay] 第 {image_index} 张图片已转发到群 {group_id}"
            )
            return
        except Exception as exc:
            logger.warning(
                f"[image_relay] 第 {image_index} 张图片原图发送到群 {group_id} 失败: {exc}"
            )

        if not self.rotate_on_failure:
            logger.error(
                f"[image_relay] 第 {image_index} 张图片转发到群 {group_id} 失败，未开启旋转重试"
            )
            return

        for angle in self.rotate_angles:
            try:
                rotated = rotate_image(
                    data, angle, self.image_format, self.jpeg_quality
                )
            except Exception as exc:
                logger.warning(
                    f"[image_relay] 第 {image_index} 张图片旋转 {angle}° 失败: {exc}"
                )
                continue
            try:
                await self._send_image(bot, group_id, rotated)
                logger.info(
                    f"[image_relay] 第 {image_index} 张图片旋转 {angle}° 后已转发到群 {group_id}"
                )
                return
            except Exception as exc:
                logger.warning(
                    f"[image_relay] 第 {image_index} 张图片旋转 {angle}° 后发送到群 {group_id} 仍失败: {exc}"
                )

        logger.error(
            f"[image_relay] 第 {image_index} 张图片尝试 {self.rotate_angles} 后仍无法转发到群 {group_id}"
        )

    async def _forward_video_to_group(
        self, bot: Any, group_id: str, path: str, media_index: int
    ) -> None:
        """转发视频：优先使用 AstrBot 文件服务 URL，失败则回退到 base64。"""
        errors: list[str] = []

        try:
            callback_video = Video.fromFileSystem(path)
            url = await callback_video.register_to_file_service()
            await self._send_payload(
                bot, group_id, [{"type": "video", "data": {"file": url}}]
            )
            logger.info(
                f"[image_relay] 第 {media_index} 个视频已转发到群 {group_id}（文件服务）"
            )
            return
        except Exception as exc:
            errors.append(f"文件服务: {exc}")
            logger.warning(
                f"[image_relay] 第 {media_index} 个视频通过文件服务发送到群 {group_id} 失败: {exc}"
            )

        try:
            data = Path(path).read_bytes()
            if not data:
                raise ValueError("视频内容为空")
            encoded = base64.b64encode(data).decode("ascii")
            await self._send_payload(
                bot,
                group_id,
                [{"type": "video", "data": {"file": f"base64://{encoded}"}}],
            )
            logger.info(
                f"[image_relay] 第 {media_index} 个视频已转发到群 {group_id}（base64）"
            )
            return
        except Exception as exc:
            errors.append(f"base64: {exc}")
            logger.warning(
                f"[image_relay] 第 {media_index} 个视频通过 base64 发送到群 {group_id} 失败: {exc}"
            )

        logger.error(
            f"[image_relay] 第 {media_index} 个视频转发到群 {group_id} 失败: {'; '.join(errors)}"
        )

    @staticmethod
    def _normalize_nodes(raw_nodes: list[Any]) -> list[dict[str, Any]]:
        """把 OneBot 返回的聊天记录节点转换为 send_group_forward_msg 节点。"""
        nodes: list[dict[str, Any]] = []
        for raw in raw_nodes:
            if not isinstance(raw, dict):
                continue
            if raw.get("type") == "node" and isinstance(raw.get("data"), dict):
                nodes.append(raw)
                continue

            data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
            sender = raw.get("sender") if isinstance(raw.get("sender"), dict) else {}
            content = raw.get("message") if raw.get("message") is not None else raw.get("content")
            if content is None:
                content = data.get("content") if data.get("content") is not None else data.get("message")
            if isinstance(content, str):
                content = [{"type": "text", "data": {"text": content}}]
            if not isinstance(content, list):
                continue

            user_id = (
                sender.get("user_id")
                or raw.get("user_id")
                or data.get("user_id")
                or data.get("uin")
                or "0"
            )
            nickname = (
                sender.get("nickname")
                or raw.get("nickname")
                or data.get("nickname")
                or data.get("name")
                or ""
            )
            nodes.append(
                {
                    "type": "node",
                    "data": {
                        "user_id": str(user_id),
                        "nickname": str(nickname),
                        "content": content,
                    },
                }
            )
        return nodes

    @classmethod
    def _extract_forward_nodes(cls, result: Any) -> list[dict[str, Any]]:
        if isinstance(result, dict):
            data = result.get("data")
            if isinstance(data, dict):
                result = data
            elif isinstance(data, list):
                result = data
            if isinstance(result, dict):
                for key in ("messages", "message"):
                    value = result.get(key)
                    if isinstance(value, list):
                        return cls._normalize_nodes(value)
            return []
        if isinstance(result, list):
            return cls._normalize_nodes(result)
        return []

    async def _fetch_forward_nodes(
        self, bot: Any, forward: Forward
    ) -> list[dict[str, Any]]:
        """尝试通过 get_forward_msg 获取聊天记录内容，作为直接转发失败的兜底。"""
        last_exc: Exception | None = None
        forward_id = str(forward.id)
        for key in ("id", "message_id"):
            try:
                result = await bot.call_action("get_forward_msg", **{key: forward_id})
            except Exception as exc:
                last_exc = exc
                continue
            nodes = self._extract_forward_nodes(result)
            if nodes:
                return nodes
        if last_exc is not None:
            raise last_exc
        return []

    async def _forward_chat_to_group(
        self, bot: Any, group_id: str, component: Any, chat_index: int
    ) -> None:
        """转发 QQ 合并聊天记录；优先原样转发，失败时尝试拉取内容后重发。"""
        try:
            if isinstance(component, Forward):
                await self._send_payload(
                    bot,
                    group_id,
                    [{"type": "forward", "data": {"id": str(component.id)}}],
                )
                logger.info(
                    f"[image_relay] 第 {chat_index} 条聊天记录已转发到群 {group_id}"
                )
                return
            if isinstance(component, Node):
                payload = await Nodes([component]).to_dict()
            elif isinstance(component, Nodes):
                payload = await component.to_dict()
            else:
                return
            result = await bot.call_action(
                "send_group_forward_msg",
                group_id=int(group_id),
                messages=payload["messages"],
            )
            self._check_result(result)
            logger.info(
                f"[image_relay] 第 {chat_index} 条聊天记录已转发到群 {group_id}"
            )
            return
        except Exception as exc:
            logger.warning(
                f"[image_relay] 第 {chat_index} 条聊天记录直接转发到群 {group_id} 失败: {exc}"
            )

        if isinstance(component, Forward):
            try:
                messages = await self._fetch_forward_nodes(bot, component)
                if not messages:
                    raise RuntimeError("未获取到聊天记录内容")
                result = await bot.call_action(
                    "send_group_forward_msg",
                    group_id=int(group_id),
                    messages=messages,
                )
                self._check_result(result)
                logger.info(
                    f"[image_relay] 第 {chat_index} 条聊天记录已转发到群 {group_id}（重新拉取）"
                )
                return
            except Exception as exc:
                logger.error(
                    f"[image_relay] 第 {chat_index} 条聊天记录重新拉取后转发到群 {group_id} 失败: {exc}"
                )

        logger.error(
            f"[image_relay] 第 {chat_index} 条聊天记录无法转发到群 {group_id}"
        )

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_private_media(self, event: AstrMessageEvent):
        if event.get_platform_name() != "aiocqhttp":
            return
        sender_id = str(event.get_sender_id() or "").strip()
        if sender_id not in self.source_users:
            return
        if self.private_only and not event.is_private_chat():
            return

        components: list[tuple[str, Any]] = []
        for component in event.get_messages():
            if isinstance(component, Image) and self.forward_images:
                components.append(("image", component))
            elif isinstance(component, Video) and self.forward_videos:
                components.append(("video", component))
            elif (
                isinstance(component, (Forward, Node, Nodes))
                and self.forward_chat_history
            ):
                components.append(("chat", component))
        if not components:
            return

        if self.stop_event:
            event.stop_event()

        if not self.target_groups:
            logger.warning("[image_relay] 未配置目标群，无法转发")
            return
        bot = getattr(event, "bot", None)
        if bot is None:
            logger.error("[image_relay] 当前事件没有 OneBot 客户端，无法转发")
            return

        valid_groups: list[str] = []
        for group_id in self.target_groups:
            if group_id.isdigit():
                valid_groups.append(group_id)
            else:
                logger.warning(f"[image_relay] 目标群号 {group_id!r} 不是数字，跳过")
        if not valid_groups:
            return

        for media_index, (kind, component) in enumerate(components, 1):
            if kind == "image":
                try:
                    image_path = await component.convert_to_file_path()
                    data = Path(image_path).read_bytes()
                except Exception as exc:
                    logger.error(
                        f"[image_relay] 第 {media_index} 张图片读取失败，跳过: {exc}"
                    )
                    continue
                if not data:
                    logger.warning(f"[image_relay] 第 {media_index} 张图片内容为空，跳过")
                    continue
                for group_id in valid_groups:
                    await self._forward_to_group(bot, group_id, data, media_index)

            elif kind == "video":
                try:
                    video_path = await component.convert_to_file_path()
                except Exception as exc:
                    logger.error(
                        f"[image_relay] 第 {media_index} 个视频读取失败，跳过: {exc}"
                    )
                    continue
                for group_id in valid_groups:
                    await self._forward_video_to_group(
                        bot, group_id, video_path, media_index
                    )

            else:
                for group_id in valid_groups:
                    await self._forward_chat_to_group(
                        bot, group_id, component, media_index
                    )

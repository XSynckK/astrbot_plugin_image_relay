"""私聊图片转发插件.

指定用户私聊发送图片时，将图片转发到指定群聊。原图发送失败时，
自动按配置角度旋转图片后重试。仅面向 aiocqhttp（OneBot v11）平台。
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
from astrbot.core.message.components import Image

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
    "接收指定用户私聊图片并转发到指定群聊，发送失败时自动旋转重试",
    "1.0.0",
)
class ImageRelayPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.source_users = _as_id_list(config.get("source_users", []))
        self.target_groups = _as_id_list(config.get("target_groups", []))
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

    async def _send_image(
        self, bot: Any, group_id: str, image_bytes: bytes
    ) -> None:
        """通过 OneBot 发送一张图片；非成功状态抛出异常。"""
        encoded = base64.b64encode(image_bytes).decode("ascii")
        payload = [
            {"type": "image", "data": {"file": f"base64://{encoded}"}},
        ]
        result = await bot.send_group_msg(group_id=int(group_id), message=payload)
        if isinstance(result, dict):
            if result.get("status") == "failed":
                raise RuntimeError(f"OneBot 返回失败: {result}")
            retcode = result.get("retcode")
            if retcode not in (None, 0):
                raise RuntimeError(f"OneBot 返回 retcode={retcode}: {result}")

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

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_private_image(self, event: AstrMessageEvent):
        if event.get_platform_name() != "aiocqhttp":
            return
        sender_id = str(event.get_sender_id() or "").strip()
        if sender_id not in self.source_users:
            return
        if self.private_only and not event.is_private_chat():
            return

        images = [
            component
            for component in event.get_messages()
            if isinstance(component, Image)
        ]
        if not images:
            return

        if self.stop_event:
            event.stop_event()

        if not self.target_groups:
            logger.warning("[image_relay] 未配置目标群，无法转发图片")
            return
        bot = getattr(event, "bot", None)
        if bot is None:
            logger.error("[image_relay] 当前事件没有 OneBot 客户端，无法转发")
            return

        for image_index, image in enumerate(images, 1):
            try:
                image_path = await image.convert_to_file_path()
                data = Path(image_path).read_bytes()
            except Exception as exc:
                logger.error(
                    f"[image_relay] 第 {image_index} 张图片读取失败，跳过: {exc}"
                )
                continue
            if not data:
                logger.warning(f"[image_relay] 第 {image_index} 张图片内容为空，跳过")
                continue
            for group_id in self.target_groups:
                if not group_id.isdigit():
                    logger.warning(
                        f"[image_relay] 目标群号 {group_id!r} 不是数字，跳过"
                    )
                    continue
                await self._forward_to_group(bot, group_id, data, image_index)

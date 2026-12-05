"""Encode Wan's RGB frames as an H.264 stream for ComfyUI's MP4 saver."""
import io
import logging
import os
from pathlib import Path
import subprocess
import tempfile

import torch


def nv12_frame(frame):
    # BT.709 limited-range Y with one interleaved Cb/Cr pair per 2x2 luma block.
    height, width, _ = frame.shape
    red, green, blue = frame[..., :3].float().clamp(0, 1).unbind(-1)
    luma = 0.2126 * red + 0.7152 * green + 0.0722 * blue
    chroma = torch.stack(((blue - luma) * (112 / 0.9278),
                          (red - luma) * (112 / 0.7874)), dim=-1)
    chroma = chroma.reshape(height // 2, 2, width // 2, 2, 2).mean(dim=(1, 3))
    packed = torch.cat((16 + 219 * luma, (128 + chroma).reshape(height // 2, width)))
    return packed.round().to(torch.uint8).cpu().numpy()


def encode_h264(images, fps, check_interrupt):
    count, height, width, channels = images.shape
    if not count or channels < 3 or height % 2 or width % 2:
        raise ValueError('H.264 VAAPI needs RGB frames with even width and height.')
    device = os.environ.get('WAN_VAAPI_DEVICE', '/dev/dri/renderD128')
    with tempfile.TemporaryDirectory() as work, tempfile.TemporaryFile() as errors:
        path = Path(work) / 'wan.mp4'
        color_tags = ['-colorspace', 'bt709', '-color_range', 'tv',
                      '-color_primaries', 'bt709', '-color_trc', 'iec61966-2-1']
        command = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-vaapi_device', device,
                   '-f', 'rawvideo', '-pixel_format', 'nv12', '-video_size', f'{width}x{height}',
                   '-framerate', str(fps), *color_tags, '-i', 'pipe:0', '-vf', 'hwupload',
                   '-c:v', 'h264_vaapi', *color_tags, str(path)]
        with subprocess.Popen(command, stdin=subprocess.PIPE, stderr=errors) as process:
            try:
                with process.stdin as stream:
                    for frame in images:
                        check_interrupt()
                        stream.write(memoryview(nv12_frame(frame)).cast('B'))
            except BrokenPipeError:
                pass  # FFmpeg's diagnostic below identifies the device/encoder error.
            except BaseException:
                process.kill()
                raise
            if process.wait():
                errors.seek(0)
                detail = errors.read().decode(errors='replace').strip()
                raise RuntimeError(f'H.264 VAAPI encoding failed on {device}: {detail}')
        logging.info('Wan encoded %d frames at %s fps using h264_vaapi on %s', count, fps, device)
        return io.BytesIO(path.read_bytes())


class WanCreateVideoVAAPI:
    CATEGORY = 'video/Wan'
    FUNCTION = 'encode'
    RETURN_TYPES = ('VIDEO',)

    @classmethod
    def INPUT_TYPES(cls):
        return {'required': {'images': ('IMAGE',),
                             'fps': ('FLOAT', {'default': 24.0, 'min': 1.0, 'max': 120.0, 'step': 1.0})}}

    def encode(self, images, fps):
        from comfy import model_management as mm
        from comfy_api.latest import InputImpl

        encoded = encode_h264(images, fps, mm.throw_exception_if_processing_interrupted)
        return (InputImpl.VideoFromFile(encoded),)

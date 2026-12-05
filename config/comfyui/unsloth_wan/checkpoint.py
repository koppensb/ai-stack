"""Read the tensor records in Unsloth's pinned TorchAO zip without importing pickle globals."""
from collections import OrderedDict
from dataclasses import dataclass
from math import prod
from pickle import Unpickler, UnpicklingError
from zipfile import ZipFile


@dataclass
class TensorRecord:
    member: str
    dtype: str
    shape: tuple


class Annotation:
    """Ignored TorchAO recipe metadata. Never instantiate classes from the checkpoint."""
    def __new__(cls, *args):
        return super().__new__(cls)


def tensor(storage, offset, shape, stride, requires_grad, hooks, dtype=None):
    if offset or any(s != prod(shape[i+1:]) for i, s in enumerate(stride) if shape[i] > 1):
        raise ValueError('Expected a contiguous Wan tensor')
    storage_dtype, member = storage
    return TensorRecord(member, dtype or storage_dtype, shape)


def wrapped_tensor(rebuild, cls, args, state):
    return {'weight': state['qdata'], 'scale': state['scale']}


class WanManifest(Unpickler):
    # Only these literal functions/types can be referenced by a REDUCE opcode.
    globals = {
        ('collections', 'OrderedDict'): OrderedDict,
        ('torch._utils', '_rebuild_tensor_v2'): tensor,
        ('torch._utils', '_rebuild_tensor_v3'): tensor,
        ('torch._tensor', '_rebuild_from_type_v2'): wrapped_tensor,
        ('torch', 'BFloat16Storage'): 'bfloat16',
        ('torch', 'FloatStorage'): 'float32',
        ('torch', 'float8_e4m3fn'): 'float8_e4m3fn',
        ('torch', 'bfloat16'): 'bfloat16',
        ('torch.storage', 'UntypedStorage'): None,
        ('torch._utils', '_rebuild_wrapper_subclass'): Annotation,
        ('torch.serialization', '_get_layout'): Annotation,
        ('torch', 'device'): Annotation,
        ('torch.torch_version', 'TorchVersion'): Annotation,
    }
    annotations = {
        ('torchao.quantization', 'Float8Tensor'),
        ('torchao.quantization.granularity', 'PerRow'),
        ('torchao.float8.inference', 'Float8MMConfig'),
        ('torchao.quantization.quantize_.common.kernel_preference', 'KernelPreference'),
        ('torchao.quantization.quantize_.workflows.float8.float8_tensor', 'QuantizeTensorToFloat8Kwargs'),
    }

    def find_class(self, module, name):
        key = (module, name)
        if key in self.annotations:
            return Annotation
        if key not in self.globals:
            raise UnpicklingError(f'Unsupported Wan checkpoint type {module}.{name}')
        return self.globals[key]

    def persistent_load(self, record):
        tag, dtype, member, device, _ = record
        if tag != 'storage' or device != 'cpu' or not member.isdecimal():
            raise ValueError('Invalid Wan storage descriptor')
        return dtype, member


def transformer_weights(path):
    import torch

    with ZipFile(path) as archive:
        manifest, = (name for name in archive.namelist() if name.endswith('/data.pkl'))
        prefix = manifest.removesuffix('data.pkl')
        with archive.open(manifest) as stream:
            package = WanManifest(stream).load()
        if package['format'] != 'unsloth_prequant_transformer_state_dict_v1':
            raise ValueError('Unsupported Wan transformer checkpoint format')

        def read(record):
            dtype = getattr(torch, record.dtype)
            data = bytearray(archive.read(prefix + 'data/' + record.member))
            return torch.frombuffer(data, dtype=dtype).reshape(record.shape)

        for name, record in package['state_dict'].items():
            if isinstance(record, TensorRecord):
                yield name, read(record), None
            else:
                yield name, read(record['weight']), read(record['scale'])

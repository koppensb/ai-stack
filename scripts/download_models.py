#!/usr/bin/env python3
"""Preview the installer model plan without resolving container image defaults."""
import argparse

from prepare_paiton import CHAT_MODELS, IMAGE_MODEL


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', action='store_true', required=True,
                        help='Show the model plan without Docker or downloads')
    parser.add_argument('--chat-model', choices=tuple(CHAT_MODELS), default='muse-glimmer-1.5-30b',
                        help='Chat backend to preview (default: Muse Glimmer)')
    parser.add_argument('--paiton', choices=('turbo', 'original'), default='turbo',
                        help='Image profile to preview (default: turbo)')
    args = parser.parse_args()
    print('Big:', args.chat_model, 'available weights:', ', '.join(CHAT_MODELS[args.chat_model].context_limits))
    print('Image generation and editing:', IMAGE_MODEL, args.paiton)
    print('WebUI: image-default embeddings, optional reranker, tokenizer and configured Whisper model')


if __name__ == '__main__':
    main()

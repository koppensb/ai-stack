#!/usr/bin/env python3
"""Preview the installer model plan without resolving container image defaults."""
import argparse


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', action='store_true', required=True,
                        help='Show the model plan without Docker or downloads')
    parser.add_argument('--paiton', choices=('turbo', 'original'), default='turbo',
                        help='Image profile to preview (default: turbo)')
    args = parser.parse_args()
    print('Big: Paiton Muse Glimmer 1.5 30B (weights selected during installation)')
    print('Image generation and editing: Paiton Qwen Image 2.1', args.paiton)
    print('WebUI: image-default embeddings, optional reranker, tokenizer and configured Whisper model')


if __name__ == '__main__':
    main()

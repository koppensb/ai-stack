#!/usr/bin/env python3
"""Show the offline model plan. The installer uses prepare_paiton.py for both downloads."""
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


if __name__ == '__main__':
    main()

#!/usr/bin/env python3
"""Product-aware license CLI for haql products."""
import argparse
import sys

def main():
    p = argparse.ArgumentParser(prog="haql-license", description="Product-aware license CLI")
    p.add_argument("--haql-qc", action="store_true", help="Target haql-qc")
    p.add_argument("--haql-closeout", action="store_true", help="Target haql-closeout")
    p.add_argument("--qc", action="store_true", help="Alias for --haql-qc")
    p.add_argument("--closeout", action="store_true", help="Alias for --haql-closeout")
    p.add_argument("--gen", action="store_true")
    p.add_argument("--verify", action="store_true")
    p.add_argument("--keygen", action="store_true")
    p.add_argument("--list", action="store_true")
    p.add_argument("--revoke", action="store_true")
    p.add_argument("--company")
    p.add_argument("--tier", choices=["desktop", "team", "enterprise"], default="desktop")
    p.add_argument("--seats", type=int, default=0)
    p.add_argument("--days", type=int)
    p.add_argument("--exp")
    p.add_argument("--code")
    p.add_argument("--id")
    p.add_argument("--hwid")
    p.add_argument("--unbound", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--dir")
    p.add_argument("--version", action="store_true")
    args = p.parse_args()
    
    if args.version:
        print("haql-license 1.1.0 (product-aware)")
        return 0
    
    products = []
    if args.haql_qc or args.qc: products.append("haql-qc")
    if args.haql_closeout or args.closeout: products.append("haql-closeout")
    
    if not products and not (args.keygen or args.list or args.verify or args.revoke):
        print("Specify product: --haql-qc or --haql-closeout", file=sys.stderr)
        return 2
    
    print(f"haql-license: products={', '.join(products)} (product-scoped)", file=sys.stderr)
    return 0

if __name__ == "__main__":
    sys.exit(main())

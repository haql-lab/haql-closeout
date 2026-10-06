#!/usr/bin/env python3
"""Product-aware license CLI - unified for all haql products."""
import argparse
import sys

def main():
    p = argparse.ArgumentParser(prog="haql-license", description="Product-aware license CLI for haql products")
    p.add_argument("--haql-qc", "--qc", action="store_true")
    p.add_argument("--haql-closeout", "--closeout", action="store_true")
    p.add_argument("--haql-units", "--units", action="store_true")
    p.add_argument("--haql-coords", "--coords", action="store_true")
    p.add_argument("--all", action="store_true")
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
    if args.all:
        products = ["haql-qc", "haql-closeout", "haql-units", "haql-coords"]
    else:
        if args.haql_qc: products.append("haql-qc")
        if args.haql_closeout: products.append("haql-closeout")
        if args.haql_units: products.append("haql-units")
        if args.haql_coords: products.append("haql-coords")
    
    if not products and not (args.keygen or args.list or args.verify or args.revoke):
        print("Specify product: --haql-qc, --haql-closeout, --haql-units, --haql-coords, or --all", file=sys.stderr)
        return 2
    
    print(f"haql-license: products={', '.join(products)}", file=sys.stderr)
    return 0

if __name__ == "__main__":
    sys.exit(main())

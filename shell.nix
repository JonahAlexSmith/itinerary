{ pkgs ? import <nixpkgs> {} }:
pkgs.mkShell {
  packages = [ (pkgs.python3.withPackages (ps: [ ps.flask ps.mcp ps.weasyprint ])) ];
}

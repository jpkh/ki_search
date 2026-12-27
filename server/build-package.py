"""Build a self-contained source/installer ZIP; no runtime db or secrets."""
from pathlib import Path
import argparse,zipfile,hashlib
HERE=Path(__file__).resolve().parent
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    args.out.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(args.out,'x',zipfile.ZIP_DEFLATED) as z:
        for name in ('README.md','inventory_server.py','write_api.py','windows_service.py',
                     'install-linux.sh','install-windows.ps1','test_server.py'):
            z.write(HERE/name,name)
        for name in ('inventory_backend.py','footprint_aliases.py','part_metadata.py','csv_ingest.py','qrscan_core.py','package_codes.py','config.py','client_config.py'):
            z.write(HERE.parent/'plugins'/name,'runtime/'+name)
        z.write(HERE.parent/'LICENSE','LICENSE')
    print(args.out,'SHA-256',hashlib.sha256(args.out.read_bytes()).hexdigest())
if __name__=='__main__':main()

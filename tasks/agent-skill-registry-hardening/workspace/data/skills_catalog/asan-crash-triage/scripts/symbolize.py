import subprocess

def run_atos(args):
    return subprocess.run(args, capture_output=True, text=True)

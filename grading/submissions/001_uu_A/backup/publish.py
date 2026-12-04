"""本地打包与Git投递分开；dry-run不创建仓库、不执行任何Git命令。"""
from __future__ import annotations
import re,shutil,subprocess
from pathlib import Path
from config import BACKUP_REPO, BACKUP_WORKDIR

def publish_package(package: Path, dry_run: bool) -> dict:
    if dry_run:
        return {"state":"dry_run","pushed":False,"message":"dry-run: 仅本地打包，不执行git或访问远程仓库"}
    if not BACKUP_REPO or "<" in BACKUP_REPO or ">" in BACKUP_REPO:
        return {"state":"not_configured","pushed":False,"message":"私有备份仓库未配置，备份包仅本地保留"}
    remote = BACKUP_REPO.startswith(("git@","ssh://","https://"))
    repo = BACKUP_WORKDIR if remote else Path(BACKUP_REPO)
    def run(args):
        try:
            proc=subprocess.run(["git",*args],cwd=repo if repo.exists() else None,
                                capture_output=True,text=True,timeout=90)
            output=re.sub(r"https://[^/\s@]+@", "https://[REDACTED]@", proc.stdout+proc.stderr)
            output=re.sub(r"sk-[A-Za-z0-9_-]{16,}","[REDACTED]",output)
            return proc.returncode,output[-2000:]
        except (OSError,subprocess.TimeoutExpired) as exc:
            return 124,type(exc).__name__
    if not (repo/".git").exists():
        if not remote:
            return {"state":"invalid_repository","pushed":False,"message":"本地备份目录不是已配置远程的Git仓库"}
        # 已创建的空工作目录可交给git clone，不在代码内生成或保存认证凭据。
        repo.parent.mkdir(parents=True,exist_ok=True)
        code,output=run(["clone",BACKUP_REPO,str(repo)])
        if code:
            return {"state":"clone_failed","pushed":False,"message":output}
    shutil.copy2(package,repo/package.name)
    for state,args in (("add",["add",package.name]),
                       ("commit",["commit","-m","backup "+package.stem]),
                       ("push",["push"])):
        code,output=run(args)
        if code:
            return {"state":state+"_failed","pushed":False,"message":output}
    return {"state":"pushed","pushed":True,"message":"git add/commit/push全部成功"}

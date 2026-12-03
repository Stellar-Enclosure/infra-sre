#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ANSIBLE_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
VENV_DIR="${CNPL_ANSIBLE_VENV:-/home/ops/.venvs/cnpl-ansible}"
PYTHON_BIN="${VENV_DIR}/bin/python"
PLAYBOOK_BIN="${VENV_DIR}/bin/ansible-playbook"
ANSIBLE_BIN="${VENV_DIR}/bin/ansible"
DEFAULTS_FILE="${ANSIBLE_DIR}/roles/gitlab_server/defaults/main.yml"

usage() {
  cat <<'EOF'
用法:
  ./scripts/upgrade-gitlab.sh --list
  ./scripts/upgrade-gitlab.sh [--check] [--skip-backup] [--update-default] <目标版本>
  ./scripts/upgrade-gitlab.sh [--check] [--skip-backup] [--update-default] --latest <主次版本系列,如 19.7>

示例:
  ./scripts/upgrade-gitlab.sh --list
  ./scripts/upgrade-gitlab.sh --check 19.6.1-ce.0.el10
  ./scripts/upgrade-gitlab.sh --update-default 19.6.1-ce.0.el10
  ./scripts/upgrade-gitlab.sh --latest 19.7

说明:
  1. GitLab 19.x 官方必停升级站点为 x.2 / x.5 / x.8 / x.11，跨站升级前请先核对官方升级路径并完成前置站点的后台迁移。
  2. 执行实际升级前建议先在 ProdPVE92 为 VM 913 创建快照；脚本默认会执行 gitlab-ctl backup-etc 与 gitlab-backup create。
  3. 仅当传入 --update-default 且真实升级成功完成后，才会更新 roles/gitlab_server/defaults/main.yml 中的 gitlab_server_package。
EOF
}

if [[ ! -x "${PLAYBOOK_BIN}" || ! -x "${ANSIBLE_BIN}" ]]; then
  echo "ERROR: 未找到可用的 Ansible 控制端 (${VENV_DIR})，请先执行 ./bootstrap-admin" >&2
  exit 1
fi

ACTION="upgrade"
DRY_RUN="false"
DO_BACKUP="true"
UPDATE_DEFAULT="false"
LATEST_SERIES=""
TARGET=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --list|--available)
      ACTION="list"
      shift
      ;;
    --check|--dry-run)
      DRY_RUN="true"
      shift
      ;;
    --skip-backup)
      DO_BACKUP="false"
      shift
      ;;
    --update-default)
      UPDATE_DEFAULT="true"
      shift
      ;;
    --latest)
      shift
      [[ $# -gt 0 ]] || { echo "ERROR: --latest 需要提供主次版本系列（例如 19.7）" >&2; exit 2; }
      LATEST_SERIES="$1"
      shift
      ;;
    -*)
      echo "ERROR: 未知参数 $1" >&2
      usage >&2
      exit 2
      ;;
    *)
      if [[ -n "${TARGET}" ]]; then
        echo "ERROR: 多余的位置参数 $1" >&2
        exit 2
      fi
      TARGET="$1"
      shift
      ;;
  esac
done

cd "${ANSIBLE_DIR}"

if [[ "${ACTION}" == "list" ]]; then
  "${ANSIBLE_BIN}" gitlab -b -m shell -a '
    set -euo pipefail
    echo "installed=$(rpm -q gitlab-ce)"
    dnf -q makecache --refresh --repo=gitlab_gitlab-ce
    dnf --showduplicates list available gitlab-ce | grep -E "gitlab-ce\." | tail -n 20
  '
  exit 0
fi

if [[ -n "${LATEST_SERIES}" ]]; then
  if [[ ! "${LATEST_SERIES}" =~ ^[0-9]+\.[0-9]+$ ]]; then
    echo "ERROR: --latest 仅接受 MAJOR.MINOR 格式（例如 19.7），收到: ${LATEST_SERIES}" >&2
    exit 2
  fi
  RESOLVED="$("${ANSIBLE_BIN}" gitlab -b -m shell -a "
    set -euo pipefail
    dnf -q makecache --refresh --repo=gitlab_gitlab-ce >/dev/null
    dnf -q repoquery --available --repoid=gitlab_gitlab-ce --qf '%{VERSION}-%{RELEASE}' 'gitlab-ce' \
      | grep -E '^${LATEST_SERIES//./\\.}\.[0-9]+-' | sort -V | tail -n 1 || true
  " | tail -n 1 | tr -d '\r')"
  if [[ -z "${RESOLVED}" || ! "${RESOLVED}" =~ ^[0-9]+\.[0-9]+\.[0-9]+- ]]; then
    echo "ERROR: 仓库 gitlab_gitlab-ce 中未找到 ${LATEST_SERIES}.* 系列可用安装包（可能尚未正式发布）。" >&2
    echo "提示: 可运行 ./scripts/upgrade-gitlab.sh --list 查看当前源内所有可用版本。" >&2
    exit 1
  fi
  TARGET="${RESOLVED}"
  echo "resolved_latest=${TARGET}"
fi

if [[ -z "${TARGET}" ]]; then
  echo "ERROR: 请指定目标版本或 --latest <series>，或使用 --list 查看可用版本。" >&2
  usage >&2
  exit 2
fi

TARGET="${TARGET#gitlab-ce-}"

"${PLAYBOOK_BIN}" playbooks/gitlab-upgrade.yml \
  -e "gitlab_upgrade_target=${TARGET}" \
  -e "gitlab_upgrade_backup=${DO_BACKUP}" \
  -e "gitlab_upgrade_dry_run=${DRY_RUN}"

if [[ "${DRY_RUN}" == "false" && "${UPDATE_DEFAULT}" == "true" ]]; then
  "${PYTHON_BIN}" - "${DEFAULTS_FILE}" "gitlab-ce-${TARGET}" <<'PY'
import pathlib, re, sys
path = pathlib.Path(sys.argv[1])
pkg = sys.argv[2]
text = path.read_text(encoding="utf-8")
updated, count = re.subn(
    r"^gitlab_server_package:\s*.*$",
    f"gitlab_server_package: {pkg}",
    text,
    count=1,
    flags=re.MULTILINE,
)
if count != 1:
    raise SystemExit(f"Failed to update gitlab_server_package in {path}")
path.write_text(updated, encoding="utf-8")
print(f"updated_default={pkg} in {path}")
PY
  echo "请复验 playbooks/gitlab.yml 与 playbooks/verify.yml 后提交 defaults 变更。"
fi

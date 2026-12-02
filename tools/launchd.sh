#!/bin/bash
# 월 배치(paper run)의 launchd 에이전트 하나. 사용자 GUI 세션에 올린다.
#
# Usage: tools/launchd.sh install | uninstall | status | print
#   install    ~/Library/LaunchAgents/com.ystudio-paper-trading.monthly.plist를 쓰고 (다시) 올린다
#   uninstall  내리고 plist를 지운다
#   status     launchctl 상태, 실행 횟수, 마지막 종료 코드
#   print      설치 없이 plist만 출력한다 (`plutil -lint -`로 검사)
#
# 매월 2일과 3일 14:30(로컬 시각)에 돈다. 3일은 재시도이고, 2일에 이미 게시했으면 변경 없이 끝난다.
# 실행 로그는 out/logs/YYYY-MM-DD.log, launchd 자체 출력은 out/logs/launchd-monthly.log다.
set -euo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
AGENTS=$HOME/Library/LaunchAgents
DOMAIN=gui/$(id -u)
LABEL=com.ystudio-paper-trading.monthly
PLIST=$AGENTS/$LABEL.plist

plist() {
  cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>-lc</string><string>uv run --frozen python -m paper run</string></array>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>HOME</key><string>$HOME</string>
    <key>PATH</key><string>$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>StartCalendarInterval</key>
  <array>
    <dict><key>Day</key><integer>2</integer><key>Hour</key><integer>14</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Day</key><integer>3</integer><key>Hour</key><integer>14</integer><key>Minute</key><integer>30</integer></dict>
  </array>
  <key>StandardOutPath</key><string>$REPO/out/logs/launchd-monthly.log</string>
  <key>StandardErrorPath</key><string>$REPO/out/logs/launchd-monthly.log</string>
</dict>
</plist>
EOF
}

case ${1:-} in
  print) plist ;;
  install)
    mkdir -p "$AGENTS" "$REPO/out/logs"
    plist >"$PLIST"
    plutil -lint -s "$PLIST"
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    launchctl bootstrap "$DOMAIN" "$PLIST"
    echo "loaded $LABEL from $PLIST" ;;
  uninstall)
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "removed $LABEL" ;;
  status)
    launchctl print "$DOMAIN/$LABEL" 2>/dev/null | grep -E "state =|runs =|last exit code =" || echo "$LABEL not loaded" ;;
  *) sed -n 2,10p "$0"; exit 2 ;;
esac

#!/bin/bash
# 合并向导变量与既有配置，生成 config.conf
# 由 install_callback / config_callback 调用。
# 规则：向导项为空 = 保持旧值；向导项非法 = 保持旧值；都没有则用默认值。
set -u

CONF="${TRIM_PKGETC:?}/config.conf"
mkdir -p "$TRIM_PKGETC" "$TRIM_PKGVAR" 2>/dev/null

get_old() {
  [ -f "$CONF" ] || return 0
  sed -n "s/^$1=//p" "$CONF" | head -n 1
}

# pick <向导值> <旧值> <默认值> [校验正则]
pick() {
  _n="$1"; _o="$2"; _d="$3"; _re="${4-}"
  if [ -n "$_n" ]; then
    if [ -z "$_re" ] || printf '%s' "$_n" | grep -Eq "$_re"; then
      printf '%s' "$_n"
      return 0
    fi
  fi
  if [ -n "$_o" ]; then
    printf '%s' "$_o"
    return 0
  fi
  printf '%s' "$_d"
}

old_button=$(get_old button)
old_command=$(get_old command)
old_cooldown=$(get_old cooldown)
old_action=$(get_old action)
old_unit=$(get_old unit)
old_boot_stop=$(get_old boot_stop)
old_led=$(get_old led)
old_led_mode=$(get_old led_mode)
old_led_ms=$(get_old led_blink_ms)
old_http_port=$(get_old http_port)
old_debug=$(get_old debug)
old_device=$(get_old device_name)
old_cmd_user=$(get_old cmd_user)
old_ctl_socket=$(get_old ctl_socket)

button_v=$(pick "${wizard_button-}" "$old_button" "BTN_2" '^BTN_[0-3]$')
command_v=$(pick "${wizard_command-}" "$old_command" "logger -t qnapbtn 前面板按键已触发" '')
cooldown_v=$(pick "${wizard_cooldown-}" "$old_cooldown" "3" '^[0-9]+$')
led_v=$(pick "${wizard_led-}" "$old_led" "qnap8528::usb" '^[A-Za-z0-9@._:-]+$')
led_mode_v=$(pick "${wizard_led_mode-}" "$old_led_mode" "solid" '^(solid|blink|off)$')
led_ms_v=$(pick "${wizard_led_blink_ms-}" "$old_led_ms" "200" '^[0-9]+$')
debug_v=$(pick "${wizard_debug-}" "$old_debug" "0" '^[01]$')
http_port_v=$(pick "${wizard_http_port-}" "$old_http_port" "8899" '^[0-9]{1,5}$')
device_v=$(pick "${wizard_device_name-}" "$old_device" "qnap8528" '^[A-Za-z0-9._:-]+$')
cmd_user_v=$(pick "${wizard_cmd_user-}" "$old_cmd_user" "root" '^(root|package)$')
ctl_socket_v=$(pick "${wizard_ctl_socket-}" "$old_ctl_socket" "/run/qnapbtn/ctl.sock" '^/[A-Za-z0-9@._/-]*$')

# 端口上限 65535：正则只管位数，范围在这里卡（超范围回落到默认 8899）
case "$http_port_v" in
  ''|*[!0-9]*) http_port_v="8899" ;;
  *) [ "$http_port_v" -gt 65535 ] && http_port_v="8899" ;;
esac

# 闪烁半周期为 0 时内核会拒绝 timer 触发器，回落到 200ms
case "$led_ms_v" in
  ''|*[!0-9]*) led_ms_v="200" ;;
  *) [ "$led_ms_v" -eq 0 ] && led_ms_v="200" ;;
esac

action_v=$(pick "${wizard_action-}" "$old_action" "command" '^(command|toggle_unit)$')
unit_v=$(pick "${wizard_unit-}" "$old_unit" "" '^[A-Za-z0-9@._-]+$')

# 动作与服务名互相约束：命令模式不留服务名；切换模式缺服务名则退回命令模式
if [ "$action_v" = "command" ]; then
  unit_v=""
fi
if [ "$action_v" = "toggle_unit" ] && [ -z "$unit_v" ]; then
  action_v="command"
fi

# boot_stop 只在切换模式下有意义
boot_stop_v=$(pick "${wizard_boot_stop-}" "$old_boot_stop" "0" '^[01]$')
if [ "$action_v" != "toggle_unit" ]; then
  boot_stop_v="0"
fi

{
  printf 'enabled=1\n'
  printf 'device_name=%s\n' "$device_v"
  printf 'button=%s\n' "$button_v"
  printf 'cooldown=%s\n' "$cooldown_v"
  printf 'command=%s\n' "$command_v"
  printf 'led=%s\n' "$led_v"
  printf 'led_mode=%s\n' "$led_mode_v"
  printf 'led_blink_ms=%s\n' "$led_ms_v"
  printf 'debug=%s\n' "$debug_v"
  printf 'http_port=%s\n' "$http_port_v"
  printf 'action=%s\n' "$action_v"
  printf 'unit=%s\n' "$unit_v"
  printf 'boot_stop=%s\n' "$boot_stop_v"
  printf 'cmd_user=%s\n' "$cmd_user_v"
  printf 'ctl_socket=%s\n' "$ctl_socket_v"
} > "$CONF"
chmod 600 "$CONF" 2>/dev/null

exit 0

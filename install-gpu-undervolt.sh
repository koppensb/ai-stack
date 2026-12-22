#!/usr/bin/env bash
# Optional Ubuntu host setup. AMDGPU OverDrive must already be enabled.
set -euo pipefail

config=/etc/gpu-undervolt.conf
helper=/usr/local/sbin/gpu-undervolt
unit=/etc/systemd/system/gpu-undervolt.service
pci=/sys/bus/pci/devices
r9700=0x7551

fail() {
    echo "gpu-undervolt: $*" >&2
    exit 1
}

usage() {
    cat <<'HELP'
Usage: sudo bash install-gpu-undervolt.sh [options]
  --gpus all|PCI_ADDRESS   All R9700 devices (default) or one 0000:03:00.0
  --memory-clock MHz       Maximum memory controller clock (default: unchanged)
  --undervolt-offset mV    Non-positive core voltage offset (default -75)
  --tdp W                  Board power cap (default and maximum 300)
  --fan-curve C:PWM,...    One hotspot temperature and PWM percent per point
                           (default: leave fan control to the driver)
  --reset                  Disable autostart and restore driver defaults

Settings apply immediately and at boot. Repeated options use the last value.
Without an R9700, a single other AMD GPU supports voltage-only tuning.
HELP
}

is_amdgpu() {
    grep -qx '0x1002' "$1/vendor" 2>/dev/null &&
        [[ $(readlink -f "$1/driver") == */amdgpu ]]
}

discover_gpus() {
    local gpu
    local -a other=()
    for gpu in "$pci"/*; do
        is_amdgpu "$gpu" || continue
        [[ ${selection:-all} == all || ${gpu##*/} == "$selection" ]] || continue
        if grep -qx "$r9700" "$gpu/device"; then
            addresses+=("${gpu##*/}")
        elif grep -q '[^[:space:]]' "$gpu/pp_od_clk_voltage" 2>/dev/null; then
            other+=("${gpu##*/}")
        fi
    done
    if (( ${#addresses[@]} )); then
        device_id=$r9700
    else
        (( ${#other[@]} )) || fail "No matching AMD GPU found. Check --gpus, amdgpu and OverDrive."
        (( ${#other[@]} == 1 )) || fail "Multiple non-R9700 GPUs found. Select one with --gpus PCI_ADDRESS."
        [[ $reset == yes || $r9700_options == no ]] || fail "Memory, power and fan options require an R9700 (1002:7551)."
        addresses=("${other[0]}")
        device_id=$(<"$pci/${addresses[0]}/device")
        echo "Using voltage-only mode for AMD $device_id."
    fi
}

# Read saved values as data. A reset also accepts the old single-address file.
read_config() {
    local key value
    # Never substitute installer defaults for missing saved limits at boot.
    memory=
    offset=
    watts=
    while IFS='=' read -r key value; do
        case "$key" in
            PCI_ADDRESS) read -r -a addresses <<< "$value" ;;
            DEVICE_ID) device_id=$value ;;
            MEMORY_CLOCK_MHZ) memory=$value ;;
            UNDERVOLT_OFFSET_MV) offset=$value ;;
            TDP_W) watts=$value ;;
            FAN_CURVE) curve=$value ;;
            *) fail "Unknown setting in $config: $key" ;;
        esac
    done < "$config"
    (( ${#addresses[@]} )) || fail "Missing PCI_ADDRESS in $config."
    [[ $reset == yes || $device_id =~ ^0x[[:xdigit:]]{4}$ ]] || fail "Missing or invalid DEVICE_ID. Rerun the installer."
}

validate_settings() {
    [[ $offset =~ ^(0|-[1-9][0-9]{0,2})$ ]] || fail "Expected an integer offset from -999 to 0 mV."
    [[ $device_id == "$r9700" ]] || return 0
    [[ -z $memory || $memory =~ ^[1-9][0-9]{0,3}$ ]] || fail "Expected a positive memory clock in MHz (up to four digits)."
    # The R9700 SMU can reject values above 300 W even when hwmon lists 330 W.
    [[ $watts =~ ^[1-9][0-9]{0,2}$ ]] && (( watts <= 300 )) || fail "Expected a power cap of 1 to 300 W."
    [[ -n $curve ]] || return 0
    local point temp pwm last_temp=-1 last_pwm=-1
    [[ $curve != *, ]] || fail "Trailing comma in fan curve."
    IFS=, read -r -a points <<< "$curve"
    for point in "${points[@]}"; do
        [[ $point =~ ^(0|[1-9][0-9]{0,2}):(0|[1-9][0-9]?|100)$ ]] || fail "Invalid fan point. Use Celsius:PWM_percent."
        temp=${point%:*}
        pwm=${point#*:}
        (( temp > last_temp && pwm >= last_pwm )) || fail "Fan temperatures must increase and PWM must not decrease."
        last_temp=$temp
        last_pwm=$pwm
    done
}

# Reject out-of-range settings before changing any card when the driver
# advertises limits. The driver still checks the specific maximum MCLK state.
check_range() {
    local od=$1 label=$2 value=$3
    local range="^${label}:[[:space:]]+(-?[0-9]+)[a-zA-Z]+[[:space:]]+(-?[0-9]+)[a-zA-Z]+"
    local line
    while IFS= read -r line; do
        if [[ $line =~ $range ]]; then
            (( value >= BASH_REMATCH[1] && value <= BASH_REMATCH[2] )) ||
                fail "$label value $value outside driver limits in $od ($line)."
            return 0
        fi
    done < "$od"
}

# Resolve hwmon afresh at every boot. Its index is not stable across restarts.
check_gpu() {
    local address=$1 gpu="$pci/$1" hwmon default minimum maximum fan
    local od="$gpu/pp_od_clk_voltage"
    is_amdgpu "$gpu" || return 1
    [[ -z $device_id || $(<"$gpu/device") == "$device_id" ]] || fail "PCI device changed at $address. Rerun the installer."
    [[ -w $od && -w $gpu/power_dpm_force_performance_level ]] &&
        grep -q '[^[:space:]]' "$od" 2>/dev/null || return 1
    [[ $device_id == "$r9700" ]] || return 0

    for hwmon in "$gpu"/hwmon/hwmon*; do
        grep -qx amdgpu "$hwmon/name" 2>/dev/null || continue
        [[ -w $hwmon/power1_cap && -r $hwmon/power1_cap_default ]] || continue
        default=$(<"$hwmon/power1_cap_default")
        [[ $default =~ ^[1-9][0-9]{0,8}$ ]] || fail "Invalid default power cap on $address."
        # Keep the same order as the validated PCI addresses.
        caps+=("$hwmon/power1_cap")
        defaults+=("$default")
        [[ $reset == no ]] || return 0
        if [[ -n $memory ]]; then
            grep -q '^OD_MCLK:' "$od" || fail "Missing memory clock controls on $address."
            check_range "$od" MCLK "$memory"
        fi
        grep -q '^OD_VDDGFX_OFFSET:' "$od" || fail "Missing voltage offset controls on $address."
        check_range "$od" VDDGFX_OFFSET "$offset"
        minimum=$(<"$hwmon/power1_cap_min")
        maximum=$(<"$hwmon/power1_cap_max")
        [[ $minimum =~ ^[0-9]+$ && $maximum =~ ^[0-9]+$ ]] &&
            (( watts * 1000000 >= minimum && watts * 1000000 <= maximum && watts * 1000000 <= default )) ||
            fail "$watts W exceeds the supported range or default cap on $address."
        if [[ -n $curve ]]; then
            fan="$gpu/gpu_od/fan_ctrl/fan_curve"
            [[ -w $fan && $(grep -Ec '^[0-9]+:' "$fan") == "${#points[@]}" ]] ||
                fail "Check fan curve support and point count in $fan."
        fi
        return 0
    done
    return 1
}

write_setting() {
    printf '%s\n' "$2" > "$1" || { echo "Failed to write '$2' to $1." >&2; return 1; }
}

restore_gpu() {
    local gpu="$pci/${addresses[$1]}" status=0
    local level="$gpu/power_dpm_force_performance_level"
    write_setting "$level" manual || status=1
    write_setting "$gpu/pp_od_clk_voltage" r || status=1
    if [[ $device_id == "$r9700" ]]; then
        write_setting "${caps[$1]}" "${defaults[$1]}" || status=1
        if [[ -w $gpu/gpu_od/fan_ctrl/fan_curve ]]; then
            write_setting "$gpu/gpu_od/fan_ctrl/fan_curve" r || status=1
        fi
    fi
    write_setting "$level" auto || status=1
    return "$status"
}

apply_gpu() {
    local address=${addresses[$1]} gpu="$pci/${addresses[$1]}" i
    local od="$gpu/pp_od_clk_voltage" level="$gpu/power_dpm_force_performance_level"
    local fan="$gpu/gpu_od/fan_ctrl/fan_curve"
    echo "Applying voltage offset $offset mV to $address."
    write_setting "$level" manual
    if [[ $device_id == "$r9700" && -n $memory ]]; then
        echo "Setting maximum MCLK to $memory MHz."
        write_setting "$od" "m 1 $memory"
    fi
    write_setting "$od" "vo $offset"
    write_setting "$od" c
    if [[ $device_id == "$r9700" ]]; then
        echo "Setting board power cap to $watts W."
        write_setting "${caps[$1]}" "$((watts * 1000000))"
        if [[ -n $curve ]]; then
            for i in "${!points[@]}"; do
                write_setting "$fan" "$i ${points[i]/:/ }"
            done
            write_setting "$fan" c
        fi
        # Manual mode is only needed for editing. Do not pin DPM states.
        write_setting "$level" auto
    fi
    cat "$od"
}

selection=
reset=no
r9700_options=no
memory=
offset=-75
watts=300
curve=
device_id=
addresses=()
caps=()
defaults=()
mode=install
if [[ ${1:-} == --apply-saved ]]; then
    mode=apply
    shift
elif [[ ${0##*/} == gpu-undervolt ]]; then
    mode=apply
fi

while (( $# )); do
    [[ $mode == install ]] || fail "Use install-gpu-undervolt.sh to change or reset settings."
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --reset) reset=yes ;;
        --gpus|--memory-clock|--undervolt-offset|--tdp|--fan-curve)
            [[ -n ${2:-} && $2 != --* && $2 != *$'\n'* ]] || fail "Missing or invalid value for $1."
            case "$1" in
                --gpus) selection=$2 ;;
                --undervolt-offset) offset=$2 ;;
                --memory-clock) memory=$2; r9700_options=yes ;;
                --tdp) watts=$2; r9700_options=yes ;;
                --fan-curve) curve=$2; r9700_options=yes ;;
            esac
            shift ;;
        *) fail "Unknown option: $1. See --help." ;;
    esac
    shift
done

[[ $(uname -s) == Linux ]] || fail "Run on the Ubuntu machine."
(( EUID == 0 )) || fail "Run with sudo."
command -v systemctl >/dev/null && [[ -d /run/systemd/system ]] || fail "A running systemd system is required."

if [[ $reset == yes && -f $unit ]]; then
    systemctl disable --now gpu-undervolt.service
fi
if [[ $mode == apply || ( $reset == yes && -z $selection && -f $config ) ]]; then
    read_config
else
    discover_gpus
fi
[[ $reset == yes ]] || validate_settings

# Check every target before the first write. Share the boot timeout across GPUs.
deadline=$((SECONDS + 30))
for address in "${addresses[@]}"; do
    [[ $address =~ ^[[:xdigit:]]{4}:[[:xdigit:]]{2}:[[:xdigit:]]{2}\.[0-7]$ ]] ||
        fail "Invalid PCI address: $address."
    until check_gpu "$address"; do
        [[ $mode == apply ]] && (( SECONDS < deadline )) ||
            fail "Check amdgpu, OverDrive and power cap controls on $address."
        sleep 1
    done
done

if [[ $reset == yes ]]; then
    status=0
    for index in "${!addresses[@]}"; do
        restore_gpu "$index" || status=1
    done
    (( status == 0 )) || fail "Reset incomplete. Check driver errors and reboot."
    echo "Restored driver defaults. Automatic startup is disabled."
    exit 0
fi

if [[ $mode == apply ]]; then
    # A rejected sysfs write can leave earlier cards tuned or edits pending.
    rollback() {
        local i
        echo "Profile failed. Attempting to restore driver defaults." >&2
        for ((i=0; i<=index; i++)); do
            restore_gpu "$i" || echo "Reset failed on ${addresses[i]}." >&2
        done
    }
    trap rollback EXIT
    for index in "${!addresses[@]}"; do
        apply_gpu "$index"
    done
    trap - EXIT
    exit 0
fi

# Removing a previously installed curve must also restore automatic control
# for this boot. Leave unrelated fan settings untouched on a fresh install.
if [[ $device_id == "$r9700" && -z $curve && -f $config ]] && grep -q '^FAN_CURVE=.' "$config"; then
    previous=$(grep '^PCI_ADDRESS=' "$config")
    for address in "${addresses[@]}"; do
        if [[ " ${previous#PCI_ADDRESS=} " == *" $address "* ]]; then
            write_setting "$pci/$address/gpu_od/fan_ctrl/fan_curve" r
        fi
    done
fi

if [[ $device_id == "$r9700" && -z $memory && -f $config ]] && grep -q '^MEMORY_CLOCK_MHZ=.' "$config"; then
    echo "Removing the saved MCLK override. Any active override may persist until reboot."
fi

install -d -m 755 /usr/local/sbin /etc/systemd/system
install -m 755 "${BASH_SOURCE[0]}" "$helper"
{
    printf 'PCI_ADDRESS=%s\nDEVICE_ID=%s\n' "${addresses[*]}" "$device_id"
    printf 'UNDERVOLT_OFFSET_MV=%s\n' "$offset"
    if [[ $device_id == "$r9700" ]]; then
        if [[ -n $memory ]]; then
            printf 'MEMORY_CLOCK_MHZ=%s\n' "$memory"
        fi
        printf 'TDP_W=%s\nFAN_CURVE=%s\n' "$watts" "$curve"
    fi
} > "$config"
chmod 644 "$config"
cat > "$unit" <<'UNIT'
[Unit]
Description=Apply AMD GPU OverDrive settings
After=systemd-modules-load.service

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/gpu-undervolt --apply-saved
RemainAfterExit=yes
TimeoutStartSec=45

[Install]
WantedBy=multi-user.target
UNIT
chmod 644 "$unit"

systemctl daemon-reload
if ! systemctl restart gpu-undervolt.service; then
    systemctl disable gpu-undervolt.service >/dev/null 2>&1 || true
    journalctl -u gpu-undervolt.service -b -n 30 --no-pager || true
    fail "Failed to apply settings. Check the service logs and autostart status."
fi
systemctl enable gpu-undervolt.service
echo "Applied settings to ${addresses[*]} and enabled automatic startup."
echo 'Logs: journalctl -u gpu-undervolt.service -b --no-pager'
echo 'Reset: sudo bash install-gpu-undervolt.sh --reset'

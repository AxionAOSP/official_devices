import argparse
import re
import sys

import generate

CONTROL_PATTERN = re.compile(r"[\x00-\x1f\x7f]")
CODENAME_PATTERN = re.compile(r"^[A-Za-z0-9_]+$")
DEVICE_PATTERN = re.compile(r"^(.+?)\s*\(([^()]+)\)\s*$")
GITHUB_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
BLOCKED_MAINTAINER_ID_CHARS = frozenset("#\\%")


def parse_args():
    parser = argparse.ArgumentParser(description="Add or transfer a device maintainer in the official registry.")
    parser.add_argument("--transfer", action="store_true", help="Transfer an existing device to the specified maintainer(s)")
    parser.add_argument("--maintainer-id", required=True, help="Build-time AXION_MAINTAINER value")
    parser.add_argument("--maintainer-name", help="Public maintainer display name (required for new maintainers)")
    parser.add_argument("--github", help="GitHub username or profile URL (required for new maintainers)")
    parser.add_argument("--device", help="Device name and codename, for example: Google Pixel 9 Pro XL (komodo)")
    parser.add_argument("--device-name", help="Public device name")
    parser.add_argument("--codename", help="Device codename")
    parser.add_argument("--co-maintainer-id", action="append", default=[], help="Additional existing maintainer ID")
    parser.add_argument("--support-group", default=None, help="Device support group URL")
    parser.add_argument("--image-url", default=None, help="Fallback device image URL")
    parser.add_argument("--status", choices=("active", "inactive"), default=None)
    parser.add_argument("--unofficial", action="store_true", help="Show the device on the website without official build detection")
    parser.add_argument("--hide-website", action="store_true", help="Keep the device out of website APIs")
    parser.add_argument("--dry-run", action="store_true", help="Validate and print the change without writing files")
    return parser.parse_args()


def clean(value, field, allow_empty=False):
    if value is None:
        if allow_empty:
            return ""
        raise ValueError(f"{field} is required")
    cleaned = value.strip()
    if not cleaned and not allow_empty:
        raise ValueError(f"{field} is required")
    if CONTROL_PATTERN.search(cleaned):
        raise ValueError(f"{field} contains control characters")
    return cleaned


def normalize_github(value):
    github = clean(value, "github")
    github = github.removeprefix("https://github.com/").removeprefix("http://github.com/").strip("/")
    if "/" in github:
        raise ValueError("github must be a username or profile URL")
    if not GITHUB_PATTERN.fullmatch(github):
        raise ValueError(f"invalid GitHub username {github}")
    return github


def normalize_maintainer_id(value):
    maintainer_id = clean(value, "maintainer-id")
    if any(char.isspace() for char in maintainer_id):
        raise ValueError("maintainer-id cannot contain whitespace")
    blocked = sorted(set(maintainer_id) & BLOCKED_MAINTAINER_ID_CHARS)
    if blocked:
        raise ValueError(f"maintainer-id contains unsupported character(s): {' '.join(blocked)}")
    return maintainer_id


def normalize_device(args, require_name=True):
    device_name = args.device_name
    codename = args.codename
    if args.device:
        match = DEVICE_PATTERN.fullmatch(clean(args.device, "device"))
        if not match:
            raise ValueError("device must look like: Device Name (codename)")
        parsed_name, parsed_codename = match.groups()
        if device_name and clean(device_name, "device-name") != parsed_name.strip():
            raise ValueError("device and device-name disagree")
        if codename and clean(codename, "codename") != parsed_codename.strip():
            raise ValueError("device and codename disagree")
        device_name = parsed_name
        codename = parsed_codename

    if require_name or device_name is not None:
        device_name = clean(device_name, "device-name")
    codename = clean(codename, "codename")
    if not CODENAME_PATTERN.fullmatch(codename):
        raise ValueError("codename can only contain letters, numbers, and underscores")
    return device_name, codename


def unique_maintainer_ids(primary, extra):
    values = [primary, *[normalize_maintainer_id(value) for value in extra]]
    return list(dict.fromkeys(values))


def registry_indexes(registry):
    maintainers = {maintainer["id"]: maintainer for maintainer in registry["maintainers"]}
    devices = {device["codename"]: device for device in registry["devices"]}
    devices_lower = {device["codename"].lower(): device for device in registry["devices"]}
    return maintainers, devices, devices_lower


def ensure_maintainer(registry, maintainer_id, name, github):
    maintainers, _, _ = registry_indexes(registry)
    existing = maintainers.get(maintainer_id)
    if existing:
        if name is not None:
            cleaned_name = clean(name, "maintainer-name")
            if existing["name"] != cleaned_name:
                raise ValueError(f"maintainer {maintainer_id} already uses name {existing['name']}")
        if github is not None:
            normalized_github = normalize_github(github)
            if existing["github_username"] != normalized_github:
                raise ValueError(f"maintainer {maintainer_id} already uses GitHub {existing['github_username']}")
        return False

    cleaned_name = clean(name, "maintainer-name")
    normalized_github = normalize_github(github)
    registry["maintainers"].append({
        "id": maintainer_id,
        "name": cleaned_name,
        "github_username": normalized_github,
    })
    return True


def add_device(registry, args, codename, device_name, maintainer_ids):
    maintainers, devices, devices_lower = registry_indexes(registry)
    if codename in devices or codename.lower() in devices_lower:
        raise ValueError(f"device {codename} already exists")
    for maintainer_id in maintainer_ids:
        if maintainer_id not in maintainers:
            raise ValueError(f"unknown co-maintainer {maintainer_id}")

    device = {
        "codename": codename,
        "name": device_name,
        "maintainers": maintainer_ids,
    }
    status = args.status or "active"
    if status != "active":
        device["status"] = status
    if args.unofficial:
        device["official"] = False
    if args.hide_website:
        device["website"] = False
    support_group = clean(args.support_group, "support-group", allow_empty=True)
    image_url = clean(args.image_url, "image-url", allow_empty=True)
    if support_group:
        device["support_group"] = support_group
    if image_url:
        device["image_url"] = image_url
    registry["devices"].append(device)
    registry["devices"] = generate.sorted_devices(registry["devices"])
    return device


def transfer_device(registry, args, codename, device_name, maintainer_ids):
    maintainers, devices, devices_lower = registry_indexes(registry)
    device = devices.get(codename)
    if device is None:
        ci_match = devices_lower.get(codename.lower())
        if ci_match is not None:
            raise ValueError(f"device {codename} not found (did you mean {ci_match['codename']}?)")
        raise ValueError(f"device {codename} not found")
    for maintainer_id in maintainer_ids:
        if maintainer_id not in maintainers:
            raise ValueError(f"unknown co-maintainer {maintainer_id}")

    previous_maintainers = list(device["maintainers"])
    if device_name is not None:
        device["name"] = device_name
    device["maintainers"] = maintainer_ids

    if args.status is not None:
        device["status"] = args.status
        if args.status == "inactive" or not args.unofficial:
            device.pop("official", None)
    if args.unofficial:
        device["official"] = False
    if args.hide_website:
        device["website"] = False

    if args.support_group is not None:
        support_group = clean(args.support_group, "support-group", allow_empty=True)
        if support_group:
            device["support_group"] = support_group
        else:
            device.pop("support_group", None)

    if args.image_url is not None:
        image_url = clean(args.image_url, "image-url", allow_empty=True)
        if image_url:
            device["image_url"] = image_url
        else:
            device.pop("image_url", None)

    registry["devices"] = generate.sorted_devices(registry["devices"])
    return device, previous_maintainers


def print_summary(maintainer_added, device, dry_run, transferred=False, previous_maintainers=None):
    if dry_run:
        mode = "validated"
    elif transferred:
        mode = "transferred"
    else:
        mode = "added"
    maintainer_mode = "new maintainer" if maintainer_added else "existing maintainer"
    print(f"{mode}: {device['codename']} / {device['name']} ({maintainer_mode})")
    print(f"official={str(generate.is_official(device)).lower()} website={str(generate.is_visible(device)).lower()} status={generate.device_status(device)}")
    print(f"maintainers={','.join(device['maintainers'])}")
    if previous_maintainers is not None:
        print(f"previous_maintainers={','.join(previous_maintainers)}")


def main():
    args = parse_args()
    try:
        maintainer_id = normalize_maintainer_id(args.maintainer_id)
        device_name, codename = normalize_device(args, require_name=not args.transfer)
        registry = generate.load_registry()
        maintainer_added = ensure_maintainer(registry, maintainer_id, args.maintainer_name, args.github)
        maintainer_ids = unique_maintainer_ids(maintainer_id, args.co_maintainer_id)
        previous_maintainers = None
        if args.transfer:
            device, previous_maintainers = transfer_device(registry, args, codename, device_name, maintainer_ids)
        else:
            device = add_device(registry, args, codename, device_name, maintainer_ids)
        generate.validate_registry(registry)
        if not args.dry_run:
            generate.generate_all(registry)
        print_summary(
            maintainer_added,
            device,
            args.dry_run,
            transferred=args.transfer,
            previous_maintainers=previous_maintainers,
        )
    except Exception as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

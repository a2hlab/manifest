#!/usr/bin/env python3
"""Make an APK's own OH bundle for an ADR-0008 managed launch, from the source Westlake host HAP.

The bundle keeps the host's program and resources unchanged; only module.json changes:
- The bundle name is the Android package, so OH installs the app under its own uid, data and token.
- The entry module's srcEntry is a dotted class name: <package>.MainAbilityStage, and
  <package>.MainAbility for the ability. OH 6.1's application manager treats such an entry as
  Cangjie (AppMgrServiceInner's IsCjApplication) and asks the CJAppSpawn spawner for the process.
  The launcher's spawn router (appspawn-x --route) serves that socket and passes the request to the
  app's own appspawn-x.
- The ability is named after the app's launcher activity, which the launcher starts with aa.
- The ability drops the enable.remove.starting.window metadata. With it, SceneBoard would also wait
  up to 5 s for the app to remove the starting window. It goes at the app's first frame anyway.
- The network permissions stay requested (INTERNET, GET_NETWORK_INFO). Of the host's user_grant
  permissions, one stays only when the APK requests the Android permission it stands for
  (--android-permission, from the APK's manifest): CAMERA for android.permission.CAMERA, MICROPHONE
  for RECORD_AUDIO, the location ones for ACCESS_FINE/COARSE_LOCATION. A development-signed bundle
  gets no restricted ACLs.

With --label and --icon (apk_identity.py reads both from the APK), resources.index also changes: app_name becomes
the app's own name, and a media resource app_icon is added for its icon, which module.json names (icon and iconId)
for the app and the ability. Without them every managed app showed the host's name and OH's default icon.
The output directory holds imehost-unsigned.hap and artifacts.json. sign_development_host.py signs
them with --managed.
"""
import argparse
import hashlib
import json
import re
import zipfile
from pathlib import Path

MANAGED_DESCRIPTION = 'Westlake managed launch (ADR-0008)'
NETWORK_PERMISSIONS = ('ohos.permission.INTERNET', 'ohos.permission.GET_NETWORK_INFO')
# The host's user_grant permissions and the Android permissions an app must request to keep each one.
ANDROID_FOR_OH = {
    'ohos.permission.CAMERA': ('android.permission.CAMERA',),
    'ohos.permission.MICROPHONE': ('android.permission.RECORD_AUDIO',),
    'ohos.permission.APPROXIMATELY_LOCATION': ('android.permission.ACCESS_COARSE_LOCATION',
                                               'android.permission.ACCESS_FINE_LOCATION'),
    'ohos.permission.LOCATION': ('android.permission.ACCESS_FINE_LOCATION',),
}
HAP = 'imehost-unsigned.hap'
# OH bundle names: 7 to 128 characters, a letter first, at least one dot. Android package names are
# stricter, so every Android package fits.
BUNDLE_NAME = re.compile(r'[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z0-9_]+)+')
CLASS_NAME = re.compile(r'[a-zA-Z_][a-zA-Z0-9_$]*(\.[a-zA-Z_][a-zA-Z0-9_$]*)+')



# restool resource types (OH ResType): STRING 9, MEDIA 19, PROF 20.
RES_STRING, RES_MEDIA = 9, 19
ICON_NAME = 'app_icon'


def _read_index(data):
    """The records of a restool resources.index: [(id, type, value bytes, name bytes)], and its 128-byte header."""
    import struct
    header = data[:128]
    if data[136:140] != b'KEYS':
        raise ValueError('Unknown resources.index layout')
    idss = struct.unpack_from('<I', data, 140)[0]
    if data[idss:idss + 4] != b'IDSS':
        raise ValueError('Unknown resources.index layout (IDSS)')
    count = struct.unpack_from('<I', data, idss + 4)[0]
    records = []
    for i in range(count):
        rid, off = struct.unpack_from('<II', data, idss + 8 + 8 * i)
        size, rtype, rid2 = struct.unpack_from('<III', data, off)
        vlen = struct.unpack_from('<H', data, off + 12)[0]
        value = data[off + 14:off + 14 + vlen]
        nlen = struct.unpack_from('<H', data, off + 14 + vlen)[0]
        name = data[off + 16 + vlen:off + 16 + vlen + nlen]
        records.append([rid, rtype, value, name])
    return header, records


def _write_index(header, records):
    import struct
    idss = 128 + 20
    body_start = idss + 8 + 8 * len(records)
    body, pairs, off = b'', b'', body_start
    for rid, rtype, value, name in records:
        rec = struct.pack('<II', rtype, rid) + struct.pack('<H', len(value)) + value + struct.pack('<H', len(name)) + name
        pairs += struct.pack('<II', rid, off)
        body += struct.pack('<I', len(rec)) + rec
        off += 4 + len(rec)
    total = body_start + len(body)
    keys = struct.pack('<II', total, 1) + b'KEYS' + struct.pack('<II', idss, 0)
    return header + keys + b'IDSS' + struct.pack('<I', len(records)) + pairs + body


def app_identity_index(data, label, icon):
    """resources.index with the app's own name for app_name and, with an icon, a media resource app_icon."""
    header, records = _read_index(data)
    if label:
        for r in records:
            if r[3] == b'app_name\0':
                r[2] = label.encode('utf-8') + b'\0'
    icon_id = None
    if icon:
        icon_id = max(r[0] for r in records) + 1
        records.append([icon_id, RES_MEDIA, ('entry/resources/base/media/%s.png' % ICON_NAME).encode() + b'\0',
                        ICON_NAME.encode() + b'\0'])
    return _write_index(header, records), icon_id


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def managed_module(module, package, activity, android_permissions=()):
    """The host HAP's module.json, changed into the app's own managed bundle."""
    if not BUNDLE_NAME.fullmatch(package) or not 7 <= len(package) <= 128:
        raise ValueError('Not an OH bundle name: ' + package)
    if not CLASS_NAME.fullmatch(activity) or len(activity) > 127:
        raise ValueError('Not an activity class name usable as an OH ability name: ' + activity)
    if not module['app']['bundleName'].startswith('org.westlake.'):
        raise ValueError('Only a source Westlake host HAP can become a managed bundle')
    result = json.loads(json.dumps(module))
    result['app']['bundleName'] = package
    entry = result['module']
    abilities = entry.get('abilities', [])
    if len(abilities) != 1:
        raise ValueError('The host HAP must declare exactly one ability, not ' + str(len(abilities)))
    ability = abilities[0]
    entry['srcEntry'] = package + '.MainAbilityStage'
    entry['description'] = MANAGED_DESCRIPTION
    ability['srcEntry'] = package + '.MainAbility'
    metadata = [m for m in ability.get('metadata', []) if m.get('name') != 'enable.remove.starting.window']
    if metadata:
        ability['metadata'] = metadata
    else:
        ability.pop('metadata', None)
    old_name, ability['name'] = ability['name'], activity
    entry['mainElement'] = activity
    android_permissions = set(android_permissions)
    permissions = [p for p in entry.get('requestPermissions', []) if p['name'] in NETWORK_PERMISSIONS
                   or android_permissions.intersection(ANDROID_FOR_OH.get(p['name'], ()))]
    for permission in permissions:
        used = permission.get('usedScene', {}).get('abilities')
        if used:
            permission['usedScene']['abilities'] = [activity if name == old_name else name for name in used]
    entry['requestPermissions'] = permissions
    return result


def make_bundle(host_build, out, package, activity, android_permissions=(), label=None, icon=None):
    host_build, out = Path(host_build), Path(out)
    if out.exists():
        raise ValueError('--out must be new')
    report = json.loads((host_build / 'artifacts.json').read_text())
    source = host_build / HAP
    if report.get('errors') or digest(source) != report['artifacts'][HAP]['sha256']:
        raise ValueError('Source host HAP differs from its build report')
    out.mkdir(parents=True)
    hap = out / HAP
    with zipfile.ZipFile(source) as archive, zipfile.ZipFile(hap, 'w') as bundle:
        icon_id = app_identity_index(archive.read('resources.index'), label, icon)[1] if icon else None
        for info in archive.infolist():
            data = archive.read(info.filename)
            if info.filename == 'module.json':
                module = managed_module(json.loads(data), package, activity, android_permissions)
                if icon:
                    # The launcher shows the app's own icon (the host's has none: OH's default puzzle piece).
                    module['app']['icon'] = '$media:' + ICON_NAME
                    module['module']['abilities'][0]['icon'] = '$media:' + ICON_NAME
                    # OH reads the numeric id the packaging tool records beside the reference (as labelId).
                    module['app']['iconId'] = icon_id
                    module['module']['abilities'][0]['iconId'] = icon_id
                data = json.dumps(module, indent=4).encode()
            elif info.filename == 'resources.index' and (label or icon):
                # The app's own name (the host's app_name was "Westlake IME host" for every app) and its icon.
                data, _ = app_identity_index(data, label, icon)
            bundle.writestr(info, data)
        if icon:
            bundle.writestr('resources/base/media/%s.png' % ICON_NAME, Path(icon).read_bytes())
    record = {'artifacts': {HAP: {'sha256': digest(hap)}}, 'errors': [],
              'managed_bundle': {'package': package, 'activity': activity, 'changed': ['module.json'] + (['resources.index'] if (label or icon) else []) + (['icon'] if icon else []),
                                 'label': label,
                                 'source_host_hap_sha256': digest(source),
                                 'source_host_build_sha256': digest(host_build / 'artifacts.json')}}
    (out / 'artifacts.json').write_text(json.dumps(record, indent=2) + '\n')
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--host-build', type=Path, required=True,
                        help='a source Westlake host build: imehost-unsigned.hap and its artifacts.json')
    parser.add_argument('--package', required=True, help="the Android package, the bundle's name")
    parser.add_argument('--activity', required=True, help="the app's launcher activity class, its ability name")
    parser.add_argument('--out', type=Path, required=True, help='a new directory')
    parser.add_argument('--android-permission', action='append', default=[],
                        help="an Android permission the APK requests; repeat (keeps the host's OH counterpart)")
    parser.add_argument('--label', help="the app's name on the home screen (its Android application label)")
    parser.add_argument('--icon', type=Path, help="the app's launcher icon as a PNG")
    args = parser.parse_args()
    record = make_bundle(args.host_build, args.out, args.package, args.activity, args.android_permission,
                         args.label, args.icon)
    print('MANAGED_BUNDLE', args.package, record['artifacts'][HAP]['sha256'])


if __name__ == '__main__':
    main()

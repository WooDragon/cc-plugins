"""Plan photo transfers from card-side XMP flags without modifying the source."""
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import PurePosixPath
import sqlite3
from xml.etree import ElementTree
from xml.parsers import expat
from xml.sax.saxutils import quoteattr


PHOTO_SUFFIXES = frozenset(
    '.3fr .arw .avif .cr2 .cr3 .crw .dcr .dng .erf .fff .heic .heif .iiq '
    '.jpe .jpeg .jpg .kdc .mef .mos .mrw .nef .nrw .orf .pef .png .raf .raw '
    '.rwl .rw2 .sr2 .srf .srw .tif .tiff .x3f'.split()
)
VIDEO_SUFFIXES = frozenset('.3gp .avi .m2t .m2ts .m4v .mkv .mov .mp4 .mpeg .mpg .mts .webm .wmv'.split())
RDF = '{http://www.w3.org/1999/02/22-rdf-syntax-ns#}'
XMP_META_TAGS = {'{adobe:ns:meta/}xmpmeta', '{adobe:ns:meta/}xapmeta'}
ADOBE_DM = '{http://ns.adobe.com/xmp/1.0/DynamicMedia/}'
NITRO = '{http://com.gentlemencoders/xmp/nitro/1.0/}'
NUMERIC_FLAGS = {'1': 'picked', '-1': 'rejected', '0': 'unmarked'}
FLAG_FIELDS = {
    ADOBE_DM + 'good': {'true': 'picked', 'false': 'rejected', '': 'unmarked'},
    ADOBE_DM + 'pick': NUMERIC_FLAGS,
    NITRO + 'Flag': NUMERIC_FLAGS,
}
DATABASE_NAME = 'photopicker.sqlite'
SELECTION_VERSION = 2
UNBOUND_PREFIX = expat.errors.codes[expat.errors.XML_ERROR_UNBOUND_PREFIX]


def group_key(path):
    return path.parent.as_posix(), path.stem.casefold()


def video_xmp_keys(path):
    return group_key(path), (path.parent.as_posix(), path.name.casefold())


def is_photo_area(path):
    parts = tuple(part.casefold() for part in path.parts)
    if any(part.startswith('.') for part in parts):
        return False  # AppleDouble, trash and other hidden card metadata.
    return ('private', 'm4root') not in zip(parts, parts[1:])


def parse_xmp(data):
    try:
        return ElementTree.fromstring(data)
    except ElementTree.ParseError as error:
        if error.code != UNBOUND_PREFIX:
            raise

        # Some XMP declares photomate on a later sibling but omits it on Structure.
        # Scan actual declarations without namespace processing, then repair only that start tag.
        parser = expat.ParserCreate()
        namespaces = set()
        start = None

        def element(name, attributes):
            nonlocal start
            if 'xmlns:photomate' in attributes:
                namespaces.add(attributes['xmlns:photomate'])
            if (name == 'photomate:Structure' and
                    (parser.CurrentLineNumber, parser.CurrentColumnNumber) == error.position):
                start = parser.CurrentByteIndex

        def reject_doctype(*_):
            raise error

        parser.StartElementHandler = element
        parser.StartDoctypeDeclHandler = reject_doctype
        try:
            parser.Parse(data, True)
        except expat.ExpatError:
            raise error from None

        tag = b'<photomate:Structure'
        if start is None or not data.startswith(tag, start) or len(namespaces) != 1:
            raise
        namespace = namespaces.pop()
        if not namespace or '{' + namespace + '}' in (ADOBE_DM, NITRO):
            raise
        declaration = f' xmlns:photomate={quoteattr(namespace)}'.encode('ascii', 'xmlcharrefreplace')
        end = start + len(tag)
        return ElementTree.fromstring(data[:end] + declaration + data[end:])


def xmp_flag(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('XMP is not a regular file')
    document = parse_xmp(path.read_bytes())
    if (document.tag not in (RDF + 'RDF', RDF + 'Description') and
            not (document.tag in XMP_META_TAGS and document.find('.//' + RDF + 'RDF') is not None)):
        raise ValueError('XML sidecar does not contain an XMP/RDF document')
    flags = set()
    for element in document.iter():
        fields = [(name, value) for name, value in element.attrib.items() if name in FLAG_FIELDS]
        if element.tag in FLAG_FIELDS:
            if len(element):
                raise ValueError('XMP flag must contain a simple value')
            fields.append((element.tag, element.text or ''))
        for name, value in fields:
            flag = FLAG_FIELDS[name].get(value.strip().casefold())
            if flag is None:
                raise ValueError(f'unsupported XMP flag value in {name.rsplit("}", 1)[-1]}')
            flags.add(flag)
    if len(flags) > 1:
        raise ValueError('conflicting XMP flags')
    return next(iter(flags), None)


def readonly_sqlite_uri(path):
    uri = path.as_uri()
    if uri.startswith('file://') and not uri.startswith('file:///'):
        # SQLite expects a UNC path with empty URI authority, such as file:////server/share.
        uri = uri.replace('file://', 'file:////', 1)
    return uri + '?mode=ro&immutable=1'


def database_rows(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('PhotoPicker database is not a regular file')
    with closing(sqlite3.connect(readonly_sqlite_uri(path), uri=True)) as database:
        return database.execute('SELECT baseName, pick FROM images').fetchall()


def check_database(root, database, groups, sidecars, evidence, issues):
    def issue(reason, name=None):
        item = {'path': database.as_posix(), 'reason': reason}
        if name is not None:
            item['group'] = database.with_name(name).as_posix()
        issues.append(item)

    try:
        rows = database_rows(root / database)
    except (OSError, ValueError, sqlite3.Error) as exc:
        issue(f'cannot read PhotoPicker database: {exc}')
        return
    seen = set()
    for name, pick in rows:
        if (not isinstance(name, str) or name in ('', '.', '..') or
                any(character in name for character in '/\\\0') or type(pick) is not int or
                str(pick) not in NUMERIC_FLAGS):
            issue('unsupported PhotoPicker image record')
            continue
        key = group_key(database.with_name(name + '.xmp'))
        if key not in groups and key not in sidecars:
            continue  # Authorized card clear can leave database history with no live files.
        if key in seen:
            issue('duplicate PhotoPicker image record', name)
            continue
        seen.add(key)
        if key not in groups:
            if pick != 0:
                issue('marked PhotoPicker record has no matching photo group', name)
            continue
        flag = evidence.get(key)
        if flag is None:
            if pick != 0:
                issue('marked PhotoPicker record has no usable XMP flag', name)
        elif flag != NUMERIC_FLAGS[str(pick)]:
            issue('PhotoPicker record and XMP flag disagree', name)


def plan_photo_selection(root, files, include_unmarked=(), skip_remaining_unmarked=False):
    """Classify photo groups from every visible photo directory in one source snapshot."""
    photos, sidecars = defaultdict(list), defaultdict(list)
    video_sidecar_keys = set()
    databases, journals = [], []
    for name, metadata in sorted(files.items()):
        path = PurePosixPath(name)
        if not is_photo_area(path):
            continue
        suffix = path.suffix.casefold()
        if suffix in PHOTO_SUFFIXES:
            photos[group_key(path)].append(path)
        elif suffix == '.xmp':
            sidecars[group_key(path)].append(path)
        elif suffix in VIDEO_SUFFIXES:
            video_sidecar_keys.update(video_xmp_keys(path))
        elif path.name.casefold() == DATABASE_NAME and metadata['size']:
            databases.append(path)
        elif path.name.casefold() in (DATABASE_NAME + '-wal', DATABASE_NAME + '-journal') and metadata['size']:
            journals.append({'path': name, 'reason': 'PhotoPicker has a nonempty SQLite journal; close it before planning'})

    groups, evidence, issues = {}, {}, list(journals)
    for key, members in photos.items():
        name = members[0].with_suffix('').as_posix()
        xmp = sidecars.get(key, [])
        flag = None
        if xmp:
            try:
                if len(xmp) > 1 or len({path.stem for path in members + xmp}) > 1:
                    raise ValueError('ambiguous same-name photo/XMP group')
                flag = xmp_flag(root / xmp[0])
            except (ElementTree.ParseError, OSError, ValueError, LookupError) as exc:
                issues.append({'path': name, 'reason': str(exc)})
                flag = 'unknown'
        evidence[key] = flag
        groups[key] = {'group': name, 'flag': flag or 'unmarked',
                       'files': sorted(path.as_posix() for path in members + xmp)}

    for key in sorted(sidecars.keys() - photos.keys() - video_sidecar_keys):
        for path in sidecars[key]:
            try:
                if xmp_flag(root / path) == 'picked':
                    issues.append({'path': path.as_posix(), 'reason': 'picked XMP has no matching photo group'})
            except (ElementTree.ParseError, OSError, ValueError, LookupError):
                # Other applications also write unrelated sidecars outside photo groups.
                continue

    if not journals:
        for database in databases:
            check_database(root, database, groups, sidecars, evidence, issues)

    counts = Counter(group['flag'] for group in groups.values())
    rule = 'review' if issues else 'picked' if counts['picked'] else 'non_rejected'
    unmarked = {group['group'] for group in groups.values() if group['flag'] == 'unmarked'}
    included = set(include_unmarked)
    if rule != 'review' and (included or skip_remaining_unmarked):
        if rule != 'picked' or not included <= unmarked:
            raise ValueError('unmarked decisions require a picked batch and matching unmarked group paths')

    archive_files = []
    for group in groups.values():
        flag = group['flag']
        if rule == 'review':
            action = 'review'
        elif flag == 'rejected':
            action = 'skip'
        elif rule == 'non_rejected' or flag == 'picked' or group['group'] in included:
            action = 'archive'
            archive_files.extend(group['files'])
        elif skip_remaining_unmarked:
            action = 'skip'
        else:
            action = 'confirm'
        group['action'] = action
    actions = Counter(group['action'] for group in groups.values())
    status = 'blocked' if issues else 'pending' if actions['confirm'] else 'ready'
    return {
        'version': SELECTION_VERSION, 'kind': 'photo-selection', 'root': str(root), 'status': status, 'rule': rule,
        'counts': {**{flag: counts[flag] for flag in ('picked', 'rejected', 'unmarked', 'unknown')},
                   'archive_groups': actions['archive'], 'skip_groups': actions['skip'],
                   'confirm_groups': actions['confirm'], 'archive_files': len(archive_files)},
        'archive_files': sorted(archive_files), 'groups': list(groups.values()), 'issues': issues,
    }

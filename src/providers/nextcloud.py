# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit, conditional Nextcloud sync. No GTK, credential store or live DB uploads."""

import base64
import hashlib
import re
from contextlib import closing
from http.client import HTTPSConnection
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.parse import quote, unquote, urlsplit
from zipfile import ZipFile

from .library_archive import _IMAGES, _records, export_library, import_library, read_manifest
from .library_compare import _MAX_MANIFEST_BYTES, SyncConflict, plan_sync


_MAX_BYTES = 1024 ** 3
_FILENAME = 'TicketBooth.zip'


class WebDAVError(Exception):
    """Only a status code may leave the transport, never a URL or response body."""


class RemoteChanged(Exception):
    """The checked server version can no longer be used."""


class UnsupportedServer(Exception):
    """A generic WebDAV endpoint may ignore conditional PUT entirely."""


class WebDAV:
    def __init__(self, folder: str, user: str, password: str):
        url = urlsplit(folder)
        if (url.scheme != 'https' or not url.hostname or url.username is not None
                or any(c in folder for c in ('?', '#', '\\'))
                or any(ord(c) <= 32 or ord(c) == 127 for c in folder)
                or not user or ':' in user or not password or url.port == 0 or url.netloc.endswith(':')):
            raise ValueError('Expected an HTTPS WebDAV folder and credentials')
        parts = [unquote(p, errors='strict') for p in url.path.strip('/').split('/')]
        if any(p in ('', '.', '..') or '/' in p or '\\' in p or not p.isprintable()
               for p in parts):
            raise ValueError('Invalid folder')
        self.host, self.port = url.hostname, url.port
        self.path = '/' + '/'.join(quote(p, safe='') for p in [*parts, _FILENAME])
        self.key = hashlib.sha256(f'{self.host}:{self.port or 443}{self.path}\0{user}'.encode()).hexdigest()
        self._auth = 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode('ascii')

    def download(self, path):
        self._request('OPTIONS')
        return self._request('GET', path)

    def confirm(self, etag, upload):
        # Revalidate the folder before interpreting a missing file or sending
        # an archive. The endpoint may have changed since the preview.
        self._request('OPTIONS')
        if self._request('HEAD', etag=etag) != etag:
            raise RemoteChanged()
        if upload is not None:
            self._request('PUT', upload, etag)

    def _request(self, method, path=None, etag=None):
        # http.client does not follow redirects or read credentials from .netrc.
        headers = {'Authorization': self._auth, 'Cache-Control': 'no-cache'}
        if etag is not None:
            headers['If-Match'] = etag
        elif method == 'PUT':
            headers['If-None-Match'] = '*'
        with closing(HTTPSConnection(self.host, self.port, timeout=30)) as connection:
            if method == 'PUT':
                size = path.stat().st_size
                if size > _MAX_BYTES:
                    raise ValueError('Archive too large')
                headers.update({'Content-Length': str(size), 'Content-Type': 'application/zip'})
                with path.open('rb') as data:
                    connection.request(method, self.path, data, headers)
            elif method == 'OPTIONS':
                folder = self.path.rpartition('/')[0] + '/'
                connection.request(method, folder, headers=headers)
            else:
                connection.request(method, self.path, headers=headers)
            with connection.getresponse() as reply:
                if method in ('GET', 'HEAD') and reply.status == 404:
                    return None
                if method == 'OPTIONS' and reply.status == 404:
                    raise UnsupportedServer()
                if reply.status in (409, 412, 423):
                    raise RemoteChanged()
                if reply.status not in ((200, 201, 204) if method == 'PUT' else (200,)):
                    raise WebDAVError(reply.status)
                if method == 'PUT':
                    return
                if method == 'OPTIONS':
                    # Do not infer conditional write support from HEAD alone.
                    features = reply.getheader('DAV', '').lower().split(',')
                    if 'nextcloud-checksum-update' not in {feature.strip() for feature in features}:
                        raise UnsupportedServer()
                    return
                tag = reply.getheader('ETag', '')
                if not re.fullmatch(r'"[!#-~]*"', tag):
                    raise RemoteChanged()
                if reply.getheader('OC-ETag') != tag:
                    raise UnsupportedServer()
                if method == 'GET':
                    length = reply.getheader('Content-Length')
                    if length and int(length) > _MAX_BYTES:
                        raise ValueError('Archive too large')
                    with path.open('xb') as target:
                        while chunk := reply.read(1024 * 1024):
                            if target.tell() + len(chunk) > _MAX_BYTES:
                                raise ValueError('Archive too large')
                            target.write(chunk)
                        if length and target.tell() != int(length):
                            raise ConnectionError('Partial transfer')
                return tag


def _check_archive(path):
    """Accept only portable snapshots, bounding repeated artwork as well as wire size."""
    if path.stat().st_size > _MAX_BYTES:
        raise ValueError('Archive too large')
    with ZipFile(path) as archive:
        data, version = read_manifest(archive, max_bytes=_MAX_MANIFEST_BYTES)
        if version != 2 or len(archive.namelist()) != len(set(archive.namelist())):
            raise ValueError('Expected a Ticket Booth v2 snapshot')
        allowed = {'version', 'movies', 'series', 'languages', 'manual_ids',
                   'manual_episode_ids', 'episode_air_dates'}
        if set(data) - allowed:
            raise ValueError('Unknown archive extension')
        if not isinstance(data.get('episode_air_dates', {}), dict):
            raise ValueError('Invalid episode air dates')
        expected = {'data.json'}
        total = 0
        for table, row, _ in _records(data):
            for name in _IMAGES[table]:
                if not row[name]:
                    continue
                if not re.fullmatch(r'images/[a-f0-9]{64}', row[name]):
                    raise ValueError('Unexpected image reference')
                expected.add(row[name])
                entry = archive.getinfo(row[name])
                total += entry.file_size
                if entry.file_size > 32 * 1024 ** 2 or total > _MAX_BYTES:
                    raise ValueError('Artwork too large')
        if expected != set(archive.namelist()):
            raise ValueError('Unexpected file in library')


class NextcloudSync:
    """One review/confirm cycle. Never hold a database lock across the network."""

    def __init__(self, client: WebDAV, directory: Path, prefix: str, *,
                 state: Path, identity: str | None):
        self.client = client
        self.directory = directory
        self.prefix = prefix
        self.state = state
        scope = state if identity is None else state / hashlib.sha256(identity.encode()).hexdigest()
        self.base = scope / (client.key + '.zip')
        self.legacy_base = None if identity is None else directory / 'nextcloud' / self.base.name
        self._temp = TemporaryDirectory(prefix='ticketbooth-')
        work = Path(self._temp.name)
        self.local = work / 'local.zip'
        self.remote = work / 'remote.zip'
        self.upload = None

    def close(self):
        self._temp.cleanup()

    def _existing_base(self):
        if self.base.exists():
            return self.base
        legacy = self.legacy_base
        if (legacy is not None and not legacy.parent.is_symlink()
                and not legacy.is_symlink() and legacy.is_file()):
            # Only the old baseline from this leased library and server/account.
            # The new common version is saved privately after successful sync.
            return legacy
        return None

    def preview(self):
        self.etag = self.client.download(self.remote)
        export_library(self.directory, self.local)
        self.receive, self.send = plan_sync(
            self._existing_base(), self.local, self.remote if self.etag else None)
        if not self.etag:
            # No remote file. Only an explicit create may publish this snapshot.
            _check_archive(self.local)
            self.upload = self.local
        else:
            _check_archive(self.remote)
            if self.send.updates or self.send.additions:
                # Start with the server's library so unsupported fields (notably
                # existing manual episodes) aren't replaced by this device's copy.
                staging = self.local.parent / 'staging'
                import_library(staging, self.remote, self.prefix)
                import_library(staging, self.local, self.prefix, sync=self.send)
                self.upload = self.local.parent / 'merged.zip'
                export_library(staging, self.upload)
                _check_archive(self.upload)

    def commit(self):
        # Do not publish a preview if the local library has since changed.
        current = self.local.parent / 'current.zip'
        export_library(self.directory, current)
        with ZipFile(self.local) as before, ZipFile(current) as now:
            if before.read('data.json') != now.read('data.json'):
                raise SyncConflict('Local snapshot changed')
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.base.parent.mkdir(mode=0o700, exist_ok=True)
        # Retain just the common manifest, never the app password or artwork.
        with NamedTemporaryFile(dir=self.base.parent, delete=False) as pending:
            pending_path = Path(pending.name)
        try:
            with ZipFile(self.upload or self.remote) as snapshot, ZipFile(pending_path, 'w') as out:
                out.writestr('data.json', snapshot.read('data.json'))
            self.client.confirm(self.etag, self.upload)
            if self.receive.updates or self.receive.additions:
                import_library(self.directory, self.remote, self.prefix, sync=self.receive)
            pending_path.replace(self.base)
        finally:
            pending_path.unlink(missing_ok=True)

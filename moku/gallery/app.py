"""App API boundary: normalized artworks, bounded search snapshots and artist reads."""
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
import html
import re
import secrets
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

from moku.gallery.search import (
    SearchInputError, SearchQuery, SearchResultIndex, build_search_tag_groups,
    parse_search_date_range, parse_search_query, parse_search_tags,
)
from moku.pixiv_adapter import (
    CONTENT_MODES, CONTENT_RESTRICTIONS, ArtworkRatingError, ArtworkVisibilityError,
    PixivPolicyError, artwork_thumbnail, image_proxy_url, is_allowed_pixiv_url,
    matches_content_mode, publication_keys, publication_timestamp, tag_matcher,
    valid_pixiv_id,
)
from moku.gallery.sessions import SEARCH_PER_PAGE
from moku.network.coordinator import checked_lock
from moku.pixiv_read_trace import trace_artwork_rows


def require_image_url(value) -> str:
    if not is_allowed_pixiv_url(value, image_only=True):
        raise PixivPolicyError("App 图片地址无效")
    return value


def proxy_image(value):
    return image_proxy_url(require_image_url(value))


def number(raw, key, *, minimum=0, optional=False):
    value = raw.get(key)
    if type(value) is not int or value < minimum:
        if optional:
            return None
        raise PixivPolicyError("App 作品字段无效：" + key)
    return value


def validate_app_artwork(raw, allow_r18=False, *, observe_audience=None):
    if not isinstance(raw, dict) or type(raw.get("visible")) is not bool:
        raise PixivPolicyError("App 作品可见性数据无效")
    if not raw["visible"] or number(raw, "restrict") != 0 or raw.get("is_muted") is True:
        raise ArtworkVisibilityError("App 作品当前不可见，请在 Pixiv 官网确认访问权限")
    restriction = number(raw, "x_restrict")
    if restriction not in CONTENT_RESTRICTIONS:
        raise PixivPolicyError("App 作品分级无效")
    rating = CONTENT_RESTRICTIONS[restriction]
    if observe_audience is not None:
        observe_audience(rating, False)
    if restriction != 0 and not allow_r18:
        raise ArtworkRatingError("App 作品不在当前内容范围")
    return rating


def normalize_work(raw, *, allow_r18=False, detail=False, observe_audience=None):
    restriction = validate_app_artwork(raw, allow_r18, observe_audience=observe_audience)
    uid, artist = raw.get("user"), None
    if isinstance(uid, dict):
        artist = str(uid.get("id", ""))
    identifier = str(raw.get("id", ""))
    if not valid_pixiv_id(identifier) or not artist or not valid_pixiv_id(artist):
        raise PixivPolicyError("App 作品身份无效")
    kind = raw.get("type")
    if kind not in {"illust", "manga", "ugoira"}:
        raise PixivPolicyError("App 作品类型不受支持")
    width, height, count = number(raw, "width", minimum=1), number(raw, "height", minimum=1), number(raw, "page_count", minimum=1)
    images, tags = raw.get("image_urls"), raw.get("tags")
    if not isinstance(tags, list):
        raise PixivPolicyError("App 标签数据无效")
    images = images if isinstance(images, dict) else {}
    thumb = artwork_thumbnail(images.get("medium")) or artwork_thumbnail(images.get("square_medium"))
    translated = []
    for tag in tags:
        if not isinstance(tag, dict) or not isinstance(tag.get("name"), str):
            raise PixivPolicyError("App 标签格式异常")
        translated.append(tag["name"])
        if isinstance(tag.get("translated_name"), str):
            translated.append(tag["translated_name"])
    ai = raw.get("illust_ai_type")
    if type(ai) is not int or ai not in {0,1,2}:
        raise PixivPolicyError("App AI 标记异常")
    day, stamp = publication_keys(raw.get("create_date"))
    item = {"id": identifier, "source": "pixiv", "restriction": restriction,
        "title": str(raw.get("title") or "未命名作品"), "artist": str(uid.get("name") or "未知画师"), "userId": artist,
        "pages": count, "width": width, "height": height, "tags": list(dict.fromkeys(translated)),
        "date": day, "sortDate": stamp,
        "bookmarks": number(raw, "total_bookmarks", optional=True), "description": html.unescape(re.sub(r"<[^>]+>", " ", str(raw.get("caption") or ""))),
        "workType": "illustration" if kind == "illust" else kind, "aiGenerated": ai == 2, "thumb": thumb,
        "qualities": [{"id":"original","label":"Pixiv 原图","width":width,"height":height},{"id":"regular","label":"Pixiv 常规预览","width":0,"height":0}],
        "formats": [{"id":"source","label":"保留源格式（推荐）"}]}
    if detail:
        pages = raw.get("meta_pages")
        if not isinstance(pages, list):
            raise PixivPolicyError("App 图片分页数据无效")
        if count > 1:
            if len(pages) != count:
                raise PixivPolicyError("App 图片页数不完整")
            normalized = []
            for page in pages:
                urls = page.get("image_urls") if isinstance(page, dict) else None
                if not isinstance(urls, dict):
                    raise PixivPolicyError("App 图片分页格式无效")
                normalized.append({"regular":proxy_image(urls.get("large") or urls.get("medium")),"original":proxy_image(urls.get("original")),"width":0,"height":0})
        else:
            single = raw.get("meta_single_page")
            if not isinstance(single, dict):
                raise PixivPolicyError("App 单图信息无效")
            original = single.get("original_image_url")
            normalized = [{"regular":proxy_image(images.get("large") or images.get("medium")),"original":proxy_image(original) if kind != "ugoira" else "","width":width,"height":height}]
        item["pageImages"] = normalized
        item["thumb"] = thumb or normalized[0]["regular"]
        if kind == "ugoira":
            item["formats"] = [{"id":"source","label":"ZIP 帧包 + 帧延迟 JSON"},{"id":"gif","label":"GIF 动图"},{"id":"mp4","label":"MP4 视频（需本机 FFmpeg）"}]
    return item


def continuation(raw, path, *, current=None, visited=()):
    value = raw.get("next_url")
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise PixivPolicyError("App 续页格式无效")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or parsed.netloc != "app-api.pixiv.net" or parsed.path != path or parsed.fragment:
        raise PixivPolicyError("App 续页地址不受信任")
    next_path = parsed.path + "?" + parsed.query
    if next_path == current or next_path in visited:
        raise PixivPolicyError("App 续页出现循环，请刷新后重试")
    return next_path


def artist_profile(raw, details=None):
    if not isinstance(raw, dict) or not valid_pixiv_id(str(raw.get("id", ""))):
        raise PixivPolicyError("App 作者身份异常")
    images = raw.get("profile_image_urls")
    if not isinstance(images, dict):
        raise PixivPolicyError("App 作者头像格式异常")
    image = images.get("medium", "")
    details = details or {}
    background = details.get("background_image_url") or ""
    return {"userId":str(raw["id"]),"name":str(raw.get("name") or "未知画师"),
        "avatar":image if is_allowed_pixiv_url(image,image_only=True) else "",
        "background":background if is_allowed_pixiv_url(background,image_only=True) else "",
        "description":str(raw.get("comment") or ""),"region":str(details.get("region") or ""),"webpage":str(details.get("webpage") or "")}


@dataclass
class SearchSource:
    path: str | None
    bound: tuple[str, None] | None = None
    visited: set[str] = field(default_factory=set)

    def continuation_path(self, raw, user_id):
        current = urlsplit(self.path)
        path = continuation(raw, current.path, current=self.path, visited=self.visited)
        if path and user_id:
            params = parse_qs(urlsplit(path).query)
            if params.get("user_id") != [user_id]:
                raise PixivPolicyError("App 作者续页身份不匹配")
            if params.get("type", ["illust"]) != parse_qs(current.query).get("type", ["illust"]):
                raise PixivPolicyError("App 作者续页作品类型不匹配")
        return path

    def advance(self, path, rows):
        self.visited.add(self.path)
        self.path = path
        if rows:
            tail = rows[-1]
            stamp = publication_timestamp(tail.get("create_date")) if isinstance(tail, dict) else ""
            # date_desc does not order IDs within the final timestamp.
            self.bound = (stamp, None) if stamp else None


def author_paths(user_id, work_type):
    # App lists animations with illustrations. Filter individual works after loading.
    kinds = ("illust", "manga")
    if work_type != "all":
        kinds = ("manga",) if work_type == "manga" else ("illust",)
    return [
        "/v1/user/illusts?" + urlencode({"user_id": user_id, "type": kind, "filter": "for_android"})
        for kind in kinds
    ]


def search_sources(user_id, work_type, groups, include_ai, dates):
    if user_id:
        for path in author_paths(user_id, work_type):
            yield SearchSource(path)
        return

    # Fetch aliases of the first tag. Every returned work must match all groups.
    for word in groups[0]:
        params = {
            "word": word, "sort": "date_desc", "search_target": "exact_match_for_tags",
            "filter": "for_android", "merge_plain_keyword_results": "true",
        }
        if not include_ai:
            params["search_ai_type"] = "1"
        if dates:
            params.update(start_date=dates.start.isoformat(), end_date=dates.end.isoformat())
        yield SearchSource("/v1/search/illust?" + urlencode(params))


def matching_works(rows, *, user_id, scope, work_type, include_ai, dates, matches_tags):
    required_type = "illust" if work_type == "illustration" else work_type
    for row in rows:
        # Skip unrelated types before decoding tags and thumbnails.
        if required_type != "all" and (not isinstance(row, dict) or row.get("type") != required_type):
            continue
        try:
            item = normalize_work(row, allow_r18=scope != "safe")
        except PixivPolicyError:
            continue  # One malformed or hidden work must not discard the rest of the page.
        if user_id and item["userId"] != user_id:
            continue
        if not matches_content_mode(item["restriction"], scope):
            continue
        if not include_ai and item["aiGenerated"]:
            continue
        if dates and not dates.contains(item["date"]):
            continue
        if matches_tags and not matches_tags(item["tags"]):
            continue
        yield item


@dataclass
class SearchSnapshot:
    sources: list[SearchSource]
    identity: str = field(default_factory=lambda: secrets.token_hex(16))
    index: SearchResultIndex = field(default_factory=SearchResultIndex)
    lock: threading.Lock = field(default_factory=threading.Lock)
    touched: float = field(default_factory=time.monotonic)
    readers: int = 0
    invalid: bool = False

    def check_valid(self):
        if self.invalid:
            raise PixivPolicyError("上次的搜索结果已过期，请重新搜索。")

    def next_source(self, target):
        """Drain rows newer than every unseen source before fetching another batch."""
        while self.index.emitted_count < target:
            active = [source for source in self.sources if source.path]
            if all(source.bound is not None for source in active):
                bound = max((source.bound for source in active), default=None)
                if self.index.advance_ready(bound, target - self.index.emitted_count):
                    continue
            return max(active, key=lambda source: source.bound or ("9999", 0), default=None)
        return None


class AppGallery:
    def __init__(self, request, check):
        self.request, self.check = request, check
        self.sessions = OrderedDict()
        self.candidate_paths = OrderedDict()
        self.lock = threading.Lock()
        self.artist_reads = OrderedDict()

    def clear(self):
        with self.lock:
            for session in self.sessions.values():
                session.invalid = True
                if not session.readers:
                    session.index.close()
            self.sessions.clear()
            self.candidate_paths.clear()
            self.artist_reads.clear()

    def _prune_search_sessions(self):
        now = time.monotonic()
        for key, session in list(self.sessions.items()):
            if not session.readers and (len(self.sessions) > 8 or now - session.touched > 1800):
                del self.sessions[key]
                session.index.close()

    @contextmanager
    def _search_session(self, key, sources, check):
        with self.lock:
            session = self.sessions.get(key)
            if session is None:
                session = SearchSnapshot(list(sources))
                self.sessions[key] = session
            self.sessions.move_to_end(key)
            session.readers += 1
            self._prune_search_sessions()
        try:
            with checked_lock(session.lock, check):
                session.check_valid()
                yield session
        finally:
            with self.lock:
                session.readers -= 1
                if session.invalid and not session.readers:
                    session.index.close()
                else:
                    session.touched = time.monotonic()
                    self._prune_search_sessions()

    def get(self, path, generation, cancel_event=None):
        self.check(generation, cancel_event)
        raw = self.request(path, lambda:self.check(generation,cancel_event))
        self.check(generation,cancel_event)
        return raw

    def detail(self, identifier, *, generation, allow_r18=False, cancel_event=None, observe_audience=None):
        raw = self.get('/v1/illust/detail?'+urlencode({'illust_id':identifier,'filter':'for_android'}),generation,cancel_event)
        item = raw.get("illust")
        if not isinstance(item, dict) or str(item.get("id")) != identifier:
            raise PixivPolicyError("App 返回的作品 ID 不匹配")
        return normalize_work(item, allow_r18=allow_r18, detail=True, observe_audience=observe_audience)

    def ugoira(self,identifier,*,generation,cancel_event=None):
        raw=self.get('/v1/ugoira/metadata?'+urlencode({'illust_id':identifier}),generation,cancel_event)
        meta=raw.get('ugoira_metadata')
        if not isinstance(meta,dict) or not isinstance(meta.get('zip_urls'),dict):raise PixivPolicyError('App 动图信息格式异常')
        src = require_image_url(meta['zip_urls'].get('medium'))
        frames = meta.get('frames')
        if not isinstance(frames,list) or not frames or any(not isinstance(f,dict) or not isinstance(f.get('file'),str) or type(f.get('delay')) is not int or f['delay']<0 for f in frames):raise PixivPolicyError('App 动图帧信息异常')
        original=meta['zip_urls'].get('large') or meta['zip_urls'].get('original')
        if not original:
            if not src.endswith('_ugoira600x600.zip'):raise PixivPolicyError('App 动图原始档地址无法确认')
            original=src[:-len('600x600.zip')]+'1920x1080.zip'
        require_image_url(original)
        return {'src':src,'originalSrc':original,'mime':'image/jpeg','frames':frames}

    def artist(self, kind, target, *, generation, page=1, cancel_event=None, refresh=False):
        if kind == 'candidates':
            if not isinstance(target,str) or not 1 <= len(target) <= 60 or not 1 <= page <= 1000:
                raise SearchInputError('作者搜索条件无效')
            with self.lock:
                checkpoint=('/v1/search/user?'+urlencode({'word':target,'filter':'for_android'}), ()) if page==1 else self.candidate_paths.get((generation,target,page))
            if not checkpoint:raise SearchInputError('作者候选分页记录已清理，请从第一页重新搜索')
            path,visited=checkpoint
            raw = self.get(path,generation,cancel_event)
            rows = raw.get('user_previews')
            if not isinstance(rows,list):raise PixivPolicyError('App 作者候选格式异常')
            profiles = [artist_profile(row.get('user')) for row in rows if isinstance(row,dict)]
            next_path=continuation(raw,'/v1/search/user',current=path,visited=visited)
            if next_path and not rows:raise PixivPolicyError('作者候选返回空续页，请稍后重试')
            if next_path:
                if parse_qs(urlsplit(next_path).query).get('word')!=[target]:raise PixivPolicyError('作者候选续页关键词不符')
                with self.lock:
                    self.candidate_paths[generation,target,page+1]=(next_path,(*visited,path))
                    while len(self.candidate_paths)>80:self.candidate_paths.popitem(last=False)
            return {'query':target,'page':page,'candidates':[p for p in profiles if p['name'].casefold()==target.casefold()],'hasMore':bool(next_path)}
        if not valid_pixiv_id(target):raise SearchInputError('作者 ID 无效')
        key=(generation,target)
        for attempt in range(2):
            self.check(generation,cancel_event)
            with self.lock:
                entry=self.artist_reads.get(key)
                if entry is None or (entry['done'].is_set() and (refresh or time.monotonic()-entry['time']>120)):
                    entry={'done':threading.Event(),'time':time.monotonic(),'raw':None,'error':None,'cancel':cancel_event}
                    self.artist_reads[key]=entry;owner=True
                else:owner=False
                self.artist_reads.move_to_end(key)
                while len(self.artist_reads)>64:self.artist_reads.popitem(last=False)
            if owner:
                try:entry['raw']=self.get('/v1/user/detail?'+urlencode({'user_id':target,'filter':'for_android'}),generation,cancel_event)
                except Exception as error:
                    entry['error']=error
                    with self.lock:
                        if self.artist_reads.get(key) is entry:self.artist_reads.pop(key)
                    raise
                finally:entry['done'].set()
            else:
                while not entry['done'].wait(.05):self.check(generation,cancel_event)
                self.check(generation,cancel_event)
                if entry['error'] is not None:
                    # A live reader may replace the cancelled owner's GET once.
                    if attempt==0 and entry['cancel'] is not None and entry['cancel'].is_set():continue
                    raise entry['error']
            break
        try:
            raw=entry['raw']
            details = raw.get('profile')
            if not isinstance(details,dict):raise PixivPolicyError('App 作者资料格式异常')
            profile = artist_profile(raw.get('user'),details)
            if profile['userId'] != target:raise PixivPolicyError('App 作者身份不匹配')
            if kind == 'profile':return profile
            return {'userId':target,'counts':{'illusts':number(details,'total_illusts'),'manga':number(details,'total_manga')},'featured':[]}
        except PixivPolicyError:
            with self.lock:
                if self.artist_reads.get(key) is entry:self.artist_reads.pop(key)
            raise

    def search(
        self, tag: str | SearchQuery, scope, page, work_type, include_ai, *, generation,
        fuzzy=False, start_date="", end_date="", snapshot_id="", cancel_event=None,
        prefetch=False, sort_source_generation=None, **unused,
    ):
        if scope not in CONTENT_MODES or work_type not in {"all", "illustration", "manga", "ugoira"}:
            raise SearchInputError("搜索范围无效")
        page = max(1, int(page))
        query = parse_search_query(tag)
        dates = parse_search_date_range(start_date, end_date)
        if query.kind == "author":
            candidates = self.artist(
                "candidates", query.value, generation=generation, cancel_event=cancel_event,
            )["candidates"]
            if len(candidates) != 1:
                raise SearchInputError("请先选择具体作者")
            query = SearchQuery("uid", candidates[0]["userId"], query.original)
        if query.kind not in {"tags", "uid"}:
            raise SearchInputError("App 列表搜索需要标签或画师 ID")

        user_id = query.value if query.kind == "uid" else None
        groups = () if user_id else build_search_tag_groups(parse_search_tags(query.value), fuzzy=fuzzy)
        key = (generation, query, scope, work_type, include_ai, groups, dates, snapshot_id)
        sources = search_sources(user_id, work_type, groups, include_ai, dates)
        matches_tags = tag_matcher(groups) if groups else None
        target = page * SEARCH_PER_PAGE

        def check():
            self.check(generation, cancel_event)

        with self._search_session(key, sources, check) as session:
            if sort_source_generation and sort_source_generation != session.identity:
                return {"sourceChanged": True, "sourceGeneration": session.identity}

            requests = 0
            started = time.monotonic()
            while source := session.next_source(target):
                if requests >= 6 or time.monotonic() - started > 40:
                    break
                raw = self.get(source.path, generation, cancel_event)
                requests += 1
                rows = raw.get("illusts")
                if not isinstance(rows, list):
                    raise PixivPolicyError("App 搜索格式异常")
                next_path = source.continuation_path(raw, user_id)
                if not rows and next_path:
                    raise PixivPolicyError("App 返回空续页，请刷新重试")

                normalized = list(matching_works(
                    rows, user_id=user_id, scope=scope, work_type=work_type,
                    include_ai=include_ai, dates=dates, matches_tags=matches_tags,
                ))
                if user_id:
                    trace_artwork_rows("app-author", "upstream", rows, mode=scope, position=requests)
                    trace_artwork_rows("app-author", "after-filter", normalized, mode=scope, position=requests)
                check()
                session.check_valid()
                session.index.add(normalized)
                source.advance(next_path, rows)

            check()
            total = session.index.emitted_count
            pending = session.index.pending_count
            unread = any(source.path for source in session.sources)
            more = bool(total > target or pending or unread)
            rows = session.index.read_results(target - SEARCH_PER_PAGE, target)
            if user_id:
                trace_artwork_rows("app-author", "result" if requests else "cached-result",
                                   rows, mode=scope, position=page)
            page_count = max(1, (total + SEARCH_PER_PAGE - 1) // SEARCH_PER_PAGE)
            session.check_valid()
            result = {
                "items": rows, "tag": query.original, "page": page, "total": total,
                "perPage": SEARCH_PER_PAGE, "hasMore": more, "snapshotId": snapshot_id,
                "availablePages": list(range(1, page_count + 1)), "preloadedThrough": page_count,
                "budgetExhausted": more and len(rows) < SEARCH_PER_PAGE,
                "orderingPending": bool(total < target and pending and unread),
            }
            if result["budgetExhausted"]:
                result["scannedBatches"] = sum(len(source.visited) for source in session.sources)
            if sort_source_generation is not None:
                result["sourceGeneration"] = session.identity
            return result

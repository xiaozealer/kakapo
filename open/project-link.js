// Used by Studio and the static open page. Parsing and formatting never contact the host.
// Keep the app URL syntax in sync with share_link.py and tests/share_links.json.
const projectLink = (() => {
  const page = "https://xiaozealer.github.io/kakapo/open/#url=";
  const app = "kakapo://open?url=";
  const encoded = /^(?:[a-z0-9\-_.!~*'()]|%[0-9a-f]{2})+$/i;
  function parse(raw) {
    if (!raw || raw.length > page.length + 3 * 2048 || /[^!-~]/.test(raw)) return null;
    try {
      const isPage = raw.startsWith(page);
      const prefix = isPage ? page : /^kakapo:\/\/open\/?\?url=/i.exec(raw)?.[0];
      const body = prefix ? raw.slice(prefix.length) : raw;
      if (prefix && !encoded.test(body)) return null;
      const url = prefix ? decodeURIComponent(body) : body;
      if (url.length > 2048 || /[^!-~]/.test(url)) return null;
      const found = /^https:\/\/([a-z0-9](?:[a-z0-9.-]*[a-z0-9])?)(?::443)?\/((?:[a-z0-9\-._~!$&'()*+,;=:@/]|%[0-9a-f]{2})*(?<!\/)\.vsproj)(?:\?(?:[a-z0-9\-._~!$&'()*+,;=:@/?]|%[0-9a-f]{2})*)?$/i.exec(url);
      if (!found) return null;
      const parsed = new URL(url);
      const host = parsed.hostname;
      if (host !== found[1].toLowerCase() || parsed.pathname !== "/" + found[2]) return null;
      const value = {url, host, path:parsed.pathname, file:found[2].split("/").pop()};
      return isPage && !webLink(value) ? null : value;
    } catch { return null; }
  }
  // Public web links deliberately exclude query credentials, local names and numeric addresses.
  // Studio still reviews direct links with a query and checks DNS and each redirect at download time.
  function webLink(value) {
    if (!value || value.url.includes("?") || !value.host.includes(".") ||
        /(?:^|\.)(?:localhost|local|internal|home|lan|home\.arpa|invalid|test|onion|\d+)$/i.test(value.host)) return null;
    return page + encodeURIComponent(value.url).replace(/[!'()*]/g, c => "%" + c.charCodeAt(0).toString(16));
  }
  return {parse, webLink, appLink: value => app + encodeURIComponent(value.url)};
})();

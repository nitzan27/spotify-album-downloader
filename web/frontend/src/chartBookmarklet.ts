/** A bookmarks-bar button for a chart page the person has open: it gathers the
 * page's album and artist links and opens this site with them after the "#",
 * which the browser never sends to a server. */

const PREFIX = '#chart='

export function chartBookmarklet(site: string): string {
  const code = `(function(){
var links=[].filter.call(document.querySelectorAll('a[href]'),function(a){return /\\/album\\/\\d|\\/release\\/(album|mixtape)\\/|\\/artist\\//.test(a.href)});
var html=links.map(function(a){var p=document.createElement('a');p.setAttribute('href',a.getAttribute('href'));p.textContent=a.textContent.trim();return p.textContent?p.outerHTML:''}).join('');
if(!html){alert('No albums found on this page.');return}
location.href=${JSON.stringify(site + '/' + PREFIX)}+encodeURIComponent(html)
})()`
  return 'javascript:' + encodeURIComponent(code)
}

/** The links the button sent, removed from the address so a reload doesn't
 * search them again. */
export function takeSentChart(): string | null {
  if (!location.hash.startsWith(PREFIX)) return null
  const sent = location.hash.slice(PREFIX.length)
  history.replaceState(null, '', location.pathname + location.search)
  try {
    return decodeURIComponent(sent)
  } catch {
    return null
  }
}

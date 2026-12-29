const WEB = /^https?:\/\//i;

/** Text from a profile file: a link only when it is an http(s) address. */
export function SafeLink({ href }: { href: string }) {
  return WEB.test(href) ? (
    <a className="underline break-all" href={href} target="_blank" rel="noreferrer noopener">
      {href}
    </a>
  ) : (
    <span className="break-all">{href}</span>
  );
}

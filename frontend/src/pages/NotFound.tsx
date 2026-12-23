import { isRouteErrorResponse, Link, useRouteError } from 'react-router'

function Message({ title, text }: { title: string; text: string }) {
  return (
    <div className="mx-auto max-w-md px-6 py-24">
      <h1 className="text-2xl font-bold tracking-tight">{title}</h1>
      <p className="mt-2 text-muted">{text}</p>
      <Link to="/" className="mt-6 inline-block font-semibold text-signal hover:underline">
        Back to Helpdeck
      </Link>
    </div>
  )
}

export function NotFoundPage() {
  return <Message title="Page not found" text="This address does not match any page. Check the link, or start again from the overview." />
}

/** Shown by the router when a page throws while rendering, instead of a blank screen. */
export function RouteErrorPage() {
  const error = useRouteError()
  if (isRouteErrorResponse(error) && error.status === 404) return <NotFoundPage />
  return <Message title="Something went wrong" text="This page hit an unexpected error. Reload it, and if it happens again, tell your admin." />
}

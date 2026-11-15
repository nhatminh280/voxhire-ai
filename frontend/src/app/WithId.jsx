import { useParams } from 'react-router-dom'

// Pages still take their id as a prop; the router reads it from the URL.
// `key` remounts the page when the id changes.
export default function WithId({ page: Page, prop }) {
  const { id } = useParams()
  return <Page key={id} {...{ [prop]: id }} />
}

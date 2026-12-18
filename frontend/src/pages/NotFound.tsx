import { Link } from 'react-router'
import { Card } from '../components/ui'

export default function NotFound() {
  return (
    <Card>
      <p className="text-sm text-ink-2">
        Nothing here. Go to the{' '}
        <Link to="/" className="text-accent hover:underline">
          overview
        </Link>
        .
      </p>
    </Card>
  )
}

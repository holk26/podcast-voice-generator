import { createFileRoute, useNavigate } from '@tanstack/react-router'
import { useEffect } from 'react'
import { useAuthStore } from '../stores/authStore'

export const Route = createFileRoute('/auth/callback')({ component: Callback })

function Callback() {
  const navigate = useNavigate()
  const loginWithToken = useAuthStore((s) => s.loginWithToken)
  useEffect(() => {
    const p = new URLSearchParams(window.location.hash.slice(1))
    const token = p.get('token'); const username = p.get('username')
    if (token && username) { loginWithToken(token, username); navigate({ to: '/' }) }
    else navigate({ to: '/login' })
  }, [loginWithToken, navigate])
  return <div className="min-h-screen bg-slate-950 text-slate-200 flex items-center justify-center">Entrando con Moonsbow Identity…</div>
}

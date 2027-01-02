import { createRootRoute, Outlet, useRouterState } from '@tanstack/react-router'
import Layout from '../components/Layout'
import LoginForm from '../components/LoginForm'
import { useAuthStore } from '../stores/authStore'

export const Route = createRootRoute({
  component: RootComponent,
})

function RootComponent() {
  const isAuthenticated = useAuthStore((state) => !!state.token)
  const pathname = useRouterState({ select: (s) => s.location.pathname })
  // La ruta del callback OIDC debe ser publica: es donde llega el token del
  // IdP en el hash. Si el root la gatea con LoginForm, el componente nunca
  // se monta, el token jamas se guarda y el login entra en loop infinito.
  const isPublicRoute = pathname === '/auth/callback'

  if (!isAuthenticated && !isPublicRoute) {
    return <LoginForm />
  }

  return (
    <Layout>
      <Outlet />
    </Layout>
  )
}

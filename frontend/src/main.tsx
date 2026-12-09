import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createBrowserRouter, RouterProvider } from 'react-router-dom'
import { App } from './app/App'
import { Prompts } from './shared/Prompts'
import './app/styles.css'

const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 15_000 } } })
const router = createBrowserRouter([{ path: '*', element: <App /> }])

createRoot(document.getElementById('root')!).render(
  <StrictMode><QueryClientProvider client={client}><Prompts><RouterProvider router={router} /></Prompts></QueryClientProvider></StrictMode>,
)

import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
// Arc 的设计变量必须先于业务样式加载
import './components/arc/foundation.css'
import './index.css'
import App from './App.tsx'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)

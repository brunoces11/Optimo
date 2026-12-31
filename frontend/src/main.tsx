import React from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import Lab from './Lab';
import TargetMode from './components/target-mode/TargetMode';
import './styles.css';

createRoot(document.getElementById('root')!).render(<React.StrictMode>{window.location.pathname.replace(/\/$/, '') === '/lab' ? <Lab /> : <App />}<TargetMode /></React.StrictMode>);

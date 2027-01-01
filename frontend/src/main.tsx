import React from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import Lab from './Lab';
import Dash from './Dash';
import TargetMode from './components/target-mode/TargetMode';
import './styles.css';

const path = window.location.pathname.replace(/\/$/, '');
createRoot(document.getElementById('root')!).render(<React.StrictMode>{path === '/lab' ? <Lab /> : path === '/dash' ? <Dash /> : <App />}<TargetMode /></React.StrictMode>);

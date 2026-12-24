import { useState } from 'react';
import { useNavigate, Link } from 'react-router-dom';
import { authAPI } from '../services/api';
import { useAuth } from '../context/AuthContext';

export default function Register() {
  const navigate = useNavigate();
  const { login } = useAuth();
  const [form, setForm] = useState({ username: '', email: '', password: '', confirmPassword: '' });
  const [error, setError]   = useState('');
  const [loading, setLoading] = useState(false);

  const handleChange = (field) => (e) => setForm(prev => ({ ...prev, [field]: e.target.value }));

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError('');
    if (form.password !== form.confirmPassword) {
      setError('Passwords do not match');
      return;
    }
    if (form.password.length < 6) {
      setError('Password must be at least 6 characters');
      return;
    }
    setLoading(true);
    try {
      const res = await authAPI.register({
        name: form.username,
        email:    form.email,
        password: form.password,
      });
      // Auto-login after register
      const loginRes = await authAPI.login({ email: form.email, password: form.password });
      login(loginRes.data.access_token, loginRes.data.user);
      navigate('/');
    } catch (err) {
      const detail = err.response?.data?.detail;
      if (typeof detail === 'string') {
        setError(detail);
      } else if (!err.response) {
        setError('Cannot reach the MarketPulse API. Check that the backend is running and connected to MongoDB.');
      } else {
        setError('Unable to register. Please check the form and try again.');
      }
    } finally {
      setLoading(false);
    }
  };

  return (
    <div style={styles.root}>
      <div style={{...styles.blob, ...styles.blob1}} />
      <div style={{...styles.blob, ...styles.blob2}} />

      <div style={styles.card}>
        {/* Left — form panel (flipped from login) */}
        <div style={styles.formPanel}>
          <div style={styles.formInner}>
            <h2 style={styles.formTitle}>Create Account</h2>
            <p style={styles.formSubtitle}>Join MarketPulse and start trading smarter</p>

            {error && <div style={styles.errorBanner}>⚠ {error}</div>}

            <form onSubmit={handleSubmit} style={styles.form}>
              <Field label="Username"         type="text"     value={form.username}        onChange={handleChange('username')}        icon={<UserIcon />}  autoFocus />
              <Field label="Email Address"    type="email"    value={form.email}           onChange={handleChange('email')}           icon={<MailIcon />} />
              <Field label="Password"         type="password" value={form.password}        onChange={handleChange('password')}        icon={<LockIcon />} />
              <Field label="Confirm Password" type="password" value={form.confirmPassword} onChange={handleChange('confirmPassword')} icon={<LockIcon />} />

              <button type="submit" disabled={loading} style={styles.submitBtn}
                onMouseOver={e => { if (!loading) { e.target.style.transform='translateY(-2px)'; e.target.style.boxShadow='0 8px 28px rgba(0,209,156,0.45)'; }}}
                onMouseOut={e => { e.target.style.transform=''; e.target.style.boxShadow='0 4px 20px rgba(0,209,156,0.3)'; }}>
                {loading ? '...' : 'Create Account →'}
              </button>
            </form>

            <p style={styles.switchText}>
              Already have an account?{' '}
              <Link to="/login" style={styles.switchLink}>Sign In →</Link>
            </p>
          </div>
        </div>

        {/* Right — brand panel */}
        <div style={styles.brandPanel}>
          <div style={styles.brandGrid} />
          <div style={styles.brandInner}>
            <div style={styles.logoMark}>M</div>
            <h1 style={styles.brandName}>Welcome!</h1>
            <p style={styles.brandTagline}>Your AI trading journey starts here</p>
            <div style={styles.featureList}>
              {['Real-time NSE/BSE prices','AI BUY/SELL/HOLD signals','Paper trading — zero risk','Technical chart analysis'].map(f => (
                <div key={f} style={styles.featureItem}>
                  <span style={styles.featureDot}>✦</span>
                  <span style={styles.featureText}>{f}</span>
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>


    </div>
  );
}

// ── Reusable Field ──────────────────────────────────────────────────────────
function Field({ label, type, value, onChange, icon, autoFocus }) {
  const [focused, setFocused] = useState(false);
  const active = focused || value.length > 0;
  return (
    <div style={styles.fieldWrap}>
      <input
        type={type} required value={value} onChange={onChange}
        autoFocus={autoFocus}
        onFocus={() => setFocused(true)} onBlur={() => setFocused(false)}
        style={{
          ...styles.input,
          borderColor: active ? '#00d09c' : 'rgba(255,255,255,0.1)',
          background:  active ? 'rgba(0,209,156,0.05)' : 'rgba(255,255,255,0.04)',
          boxShadow:   active ? '0 0 0 3px rgba(0,209,156,0.1)' : 'none',
        }}
        placeholder=""
      />
      <label style={{
        ...styles.fieldLabel,
        top:        active ? '-9px' : '50%',
        fontSize:   active ? '11px' : '14px',
        color:      active ? '#00d09c' : 'rgba(255,255,255,0.35)',
        background: active ? '#12121f' : 'transparent',
        padding:    active ? '0 4px' : '0',
        transform:  active ? 'translateY(0)' : 'translateY(-50%)',
      }}>
        {label}
      </label>
      <span style={{...styles.fieldIcon, color: active ? '#00d09c' : 'rgba(255,255,255,0.2)'}}>
        {icon}
      </span>
    </div>
  );
}

function UserIcon() { return <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>; }
function MailIcon() { return <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M4 4h16c1.1 0 2 .9 2 2v12c0 1.1-.9 2-2 2H4c-1.1 0-2-.9-2-2V6c0-1.1.9-2 2-2z"/><polyline points="22,6 12,13 2,6"/></svg>; }
function LockIcon() { return <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>; }

// ── Styles ──────────────────────────────────────────────────────────────────
const styles = {
  root: {
    minHeight: '100vh', display: 'flex', flexDirection: 'column',
    alignItems: 'center', justifyContent: 'center',
    background: '#0d0d1a', padding: '20px',
    fontFamily: "'Poppins', sans-serif", position: 'relative', overflow: 'hidden',
  },
  blob: { position: 'fixed', borderRadius: '50%', filter: 'blur(80px)', opacity: 0.12, pointerEvents: 'none' },
  blob1: { width: 400, height: 400, background: '#00d09c', top: -100, left: -100 },
  blob2: { width: 300, height: 300, background: '#00d4ff', bottom: -80, right: -80 },
  card: {
    position: 'relative', zIndex: 1,
    width: '100%', maxWidth: 900, display: 'flex',
    borderRadius: 24, overflow: 'hidden',
    border: '1px solid rgba(0,209,156,0.2)',
    boxShadow: '0 0 60px rgba(0,209,156,0.1), 0 40px 80px rgba(0,0,0,0.5)',
  },
  formPanel: {
    flex: 1, background: '#12121f',
    display: 'flex', alignItems: 'center', justifyContent: 'center',
    padding: '44px 48px',
  },
  formInner: { width: '100%', maxWidth: 340 },
  formTitle: { fontSize: 26, fontWeight: 700, color: '#fff', margin: '0 0 6px', letterSpacing: -0.5 },
  formSubtitle: { fontSize: 13, color: 'rgba(255,255,255,0.35)', margin: '0 0 24px' },
  errorBanner: {
    background: 'rgba(235,91,60,0.1)', border: '1px solid rgba(235,91,60,0.3)',
    borderRadius: 10, padding: '10px 14px', fontSize: 13, color: '#eb5b3c', marginBottom: 18,
  },
  form: { display: 'flex', flexDirection: 'column', gap: 20 },
  fieldWrap: { position: 'relative' },
  input: {
    width: '100%', height: 50,
    border: '1.5px solid', borderRadius: 12,
    padding: '0 44px 0 16px',
    fontSize: 15, fontWeight: 500, color: '#fff',
    fontFamily: "'Poppins', sans-serif",
    outline: 'none', transition: 'all 0.3s ease',
    boxSizing: 'border-box',
  },
  fieldLabel: {
    position: 'absolute', left: 16, transition: 'all 0.25s ease',
    pointerEvents: 'none', fontFamily: "'Poppins', sans-serif",
    fontWeight: 500,
  },
  fieldIcon: {
    position: 'absolute', right: 14, top: '50%',
    transform: 'translateY(-50%)', transition: 'color 0.3s',
    display: 'flex', alignItems: 'center',
  },
  submitBtn: {
    width: '100%', height: 50,
    background: 'linear-gradient(135deg,#00d09c,#00b889)',
    border: 'none', borderRadius: 12,
    fontSize: 15, fontWeight: 700, color: '#0d0d1a',
    cursor: 'pointer', fontFamily: "'Poppins', sans-serif",
    transition: 'all 0.3s ease', marginTop: 2,
    boxShadow: '0 4px 20px rgba(0,209,156,0.3)',
  },
  switchText: { textAlign: 'center', marginTop: 20, fontSize: 13, color: 'rgba(255,255,255,0.35)' },
  switchLink: { color: '#00d09c', fontWeight: 600, textDecoration: 'none' },
  brandPanel: {
    width: '40%', minWidth: 220,
    background: 'linear-gradient(135deg, #0a2018 0%, #0d2e1f 50%, #091a10 100%)',
    padding: '50px 36px', display: 'flex', alignItems: 'center', justifyContent: 'center',
    position: 'relative', overflow: 'hidden',
    borderLeft: '1px solid rgba(0,209,156,0.12)',
  },
  brandGrid: {
    position: 'absolute', inset: 0,
    backgroundImage: 'linear-gradient(rgba(0,209,156,0.05) 1px,transparent 1px),linear-gradient(90deg,rgba(0,209,156,0.05) 1px,transparent 1px)',
    backgroundSize: '32px 32px',
  },
  brandInner: { position: 'relative', zIndex: 1, textAlign: 'center', color: '#fff' },
  logoMark: {
    width: 68, height: 68, borderRadius: 18,
    background: 'linear-gradient(135deg,#00d09c,#00b889)',
    display: 'flex', alignItems: 'center', justifyContent: 'center',
    margin: '0 auto 18px',
    fontSize: 30, fontWeight: 700, color: '#0d0d1a', fontFamily: 'monospace',
    boxShadow: '0 0 30px rgba(0,209,156,0.4)',
  },
  brandName: {
    fontSize: 26, fontWeight: 800, margin: '0 0 6px',
    background: 'linear-gradient(135deg,#fff,#00d09c)',
    WebkitBackgroundClip: 'text', WebkitTextFillColor: 'transparent',
    backgroundClip: 'text', letterSpacing: -0.5,
  },
  brandTagline: { fontSize: 12, color: 'rgba(255,255,255,0.4)', marginBottom: 28, letterSpacing: 0.3 },
  featureList: { display: 'flex', flexDirection: 'column', gap: 12, textAlign: 'left' },
  featureItem: { display: 'flex', alignItems: 'center', gap: 10 },
  featureDot: { color: '#00d09c', fontSize: 12, flexShrink: 0 },
  featureText: { fontSize: 13, color: 'rgba(255,255,255,0.6)', fontWeight: 400 },
  footer: { position: 'relative', zIndex: 1, marginTop: 24, fontSize: 13, color: 'rgba(255,255,255,0.25)', fontFamily: "'Poppins',sans-serif" },
};
import api from './http';

// Authentication Services
export const authService = {
  // Email/password login; may return requires_2fa instead of tokens.
  login: async (credentials: any) => {
    const res = await api.post('/auth/login', credentials);
    return res.data;
  },
  // Creates a new account.
  register: async (userData: any) => {
    const res = await api.post('/auth/register', userData);
    return res.data;
  },
  // Returns the current user profile.
  getMe: async () => {
    const res = await api.get('/auth/me');
    return res.data;
  },
  // Signs in with a Google ID token.
  google: async (idToken: string) => {
    const res = await api.post('/auth/google', { id_token: idToken });
    return res.data;
  },
  // Changes (or sets) the current user password.
  changePassword: async (data: { current_password?: string; new_password: string }) => {
    const res = await api.post('/auth/change-password', data);
    return res.data;
  },
  // Requests a password-reset email.
  forgotPassword: async (email: string) => {
    const res = await api.post('/auth/forgot-password', { email });
    return res.data;
  },
  // Sets a new password using the emailed reset token.
  resetPassword: async (token: string, new_password: string) => {
    const res = await api.post('/auth/reset-password', { token, new_password });
    return res.data;
  },
  // Verifies an email address using a link token.
  verifyEmail: async (token: string) => {
    const res = await api.post('/auth/verify-email', { token });
    return res.data;
  },
  // Verifies an email address using a code typed by the user.
  verifyEmailCode: async (email: string, code: string) => {
    const res = await api.post('/auth/verify-email-code', { email, code });
    return res.data;
  },
  // Sends the verification email again.
  resendVerification: async (email: string) => {
    const res = await api.post('/auth/resend-verification', { email });
    return res.data;
  },
  // Gets a new access token from a refresh token (manual call).
  refresh: async (refreshToken: string) => {
    const res = await api.post('/auth/refresh', { refresh_token: refreshToken });
    return res.data;
  },
  // --- Two-factor authentication ---
  // login() above may resolve with { requires_2fa: true, temp_token } instead of a
  // normal token payload - see backend/app/auth/routes.py login(). The caller (see
  // AuthContext.login) checks for that shape and, if present, does NOT treat it as
  // a completed sign-in; the frontend then collects a code and calls this instead.
  verifyTwoFactorLogin: async (tempToken: string, code: string) => {
    const res = await api.post('/auth/2fa/verify-login', { temp_token: tempToken, code });
    return res.data;
  },
  // Whether 2FA is enabled for the current user.
  twoFactorStatus: async (): Promise<{ is_2fa_enabled: boolean }> => {
    const res = await api.get('/auth/2fa/status');
    return res.data;
  },
  // Starts 2FA setup: returns secret and QR code.
  twoFactorSetup: async (): Promise<{ secret: string; otpauth_uri: string; qr_code_base64: string }> => {
    const res = await api.post('/auth/2fa/setup');
    return res.data;
  },
  // Confirms a code to turn 2FA on; returns backup codes.
  twoFactorEnable: async (code: string): Promise<{ backup_codes: string[] }> => {
    const res = await api.post('/auth/2fa/enable', { code });
    return res.data;
  },
  // Turns 2FA off (needs password or code).
  twoFactorDisable: async (data: { password?: string; code?: string }) => {
    const res = await api.post('/auth/2fa/disable', data);
    return res.data;
  },
  // Public form: asks an admin for a teacher account.
  requestTeacherAccess: async (data: { email: string; full_name: string; reason?: string }) => {
    const res = await api.post('/auth/teacher-requests', data);
    return res.data;
  },
  // Uploads a profile photo.
  uploadAvatar: async (file: File) => {
    const formData = new FormData();
    formData.append('file', file);
    const res = await api.post('/auth/me/avatar', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 60000,
    });
    return res.data;
  },
  // Removes the profile photo.
  deleteAvatar: async () => {
    const res = await api.delete('/auth/me/avatar');
    return res.data;
  },
};

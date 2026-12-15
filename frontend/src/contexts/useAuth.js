// Auth context object and hook. Kept apart from the <AuthProvider> component (AuthContext.jsx) so that file
// exports only components, which React Fast Refresh needs.
import { createContext, useContext } from 'react';

export const AuthContext = createContext(null);

export const useAuth = () => {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return context;
};
